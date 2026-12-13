"""Browser-facing pages: first passkey setup, login, OAuth consent (admin pages: admin.py).

JSON endpoints accept only same-origin requests (Origin header). Pages are rendered on
the server and send a strict Content Security Policy.
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from .auth.passkeys import PasskeyError, PasskeyManager, SetupCode
from .auth.provider import Provider
from .auth.tokens import WebSessions

log = logging.getLogger("framescribe.web")
HERE = Path(__file__).parent

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; form-action 'self'; "
    "frame-ancestors 'none'; base-uri 'none'"
)
_templates = Environment(
    loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape(["html"])
)


class SecurityHeaders:
    """Headers for everything that is not the MCP endpoint."""

    def __init__(self, app: ASGIApp, skip_prefixes: tuple[str, ...] = ("/mcp",)) -> None:
        self.app = app
        self.skip = skip_prefixes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"].startswith(self.skip):
            await self.app(scope, receive, send)
            return

        async def wrapped(message: Any) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers += [
                    (b"content-security-policy", CSP.encode()),
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"x-frame-options", b"DENY"),
                    (b"cache-control", b"no-store"),
                ]
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, wrapped)


class WebAuth:
    def __init__(
        self,
        public_url: str,
        passkeys: PasskeyManager,
        setup: SetupCode,
        sessions: WebSessions,
        provider: Provider,
    ) -> None:
        parts = urlsplit(public_url)
        self.origin = f"{parts.scheme}://{parts.netloc}"
        self.secure = parts.scheme == "https"
        self.passkeys = passkeys
        self.setup = setup
        self.sessions = sessions
        self.provider = provider
        self._setup_flows: set[str] = set()

    # -- helpers shared with admin pages --

    def session_token(self, request: Request) -> str | None:
        return request.cookies.get(WebSessions.COOKIE)

    def logged_in(self, request: Request) -> bool:
        return self.sessions.valid(self.session_token(request))

    def csrf(self, request: Request) -> str:
        token = self.session_token(request) or ""
        return hashlib.sha256(b"csrf:" + token.encode()).hexdigest()[:32]

    def csrf_ok(self, request: Request, supplied: str | None) -> bool:
        import hmac

        return bool(supplied) and hmac.compare_digest(supplied or "", self.csrf(request))

    def same_origin(self, request: Request) -> bool:
        origin = request.headers.get("origin")
        return origin == self.origin

    def render(self, request: Request, name: str, status: int = 200, **ctx: Any) -> HTMLResponse:
        logged_in = self.logged_in(request)
        html = _templates.get_template(name).render(
            logged_in=logged_in,
            csrf=self.csrf(request) if logged_in else None,
            host=urlsplit(self.origin).netloc,
            **ctx,
        )
        return HTMLResponse(html, status_code=status)

    def _login_response(self, redirect: str) -> JSONResponse:
        resp = JSONResponse({"redirect": redirect})
        resp.set_cookie(
            WebSessions.COOKIE,
            self.sessions.create(),
            max_age=int(self.sessions.ttl),
            httponly=True,
            secure=self.secure,
            samesite="lax",
            path="/",
        )
        return resp

    async def _json(self, request: Request) -> dict[str, Any] | None:
        if not self.same_origin(request):
            return None
        try:
            body = await request.json()
        except ValueError:
            return None
        return body if isinstance(body, dict) else None

    # -- pages --

    async def index(self, request: Request) -> Response:
        if self.passkeys.count() == 0:
            return RedirectResponse("/setup", status_code=303)
        return RedirectResponse("/admin", status_code=303)

    async def setup_page(self, request: Request) -> Response:
        if self.passkeys.count() > 0 or not self.setup.active:
            return self.render(
                request, "message.html", 404, title="Not available", message="Setup is complete."
            )
        return self.render(request, "setup.html", title="Setup", rp_id=self.passkeys.rp_id)

    async def login_page(self, request: Request) -> Response:
        if self.passkeys.count() == 0:
            return RedirectResponse("/setup", status_code=303)
        next_url = _local(request.query_params.get("next")) or "/admin"
        return self.render(request, "login.html", title="Log in", next=next_url)

    async def logout(self, request: Request) -> Response:
        form = await request.form()
        if self.csrf_ok(request, str(form.get("csrf") or "")):
            self.sessions.delete(self.session_token(request))
        resp = RedirectResponse("/login", status_code=303)
        resp.delete_cookie(WebSessions.COOKIE, path="/")
        return resp

    async def consent_page(self, request: Request) -> Response:
        pending = self.provider.pending(request.query_params.get("request", ""))
        if pending is None:
            return self.render(
                request,
                "message.html",
                400,
                title="Request expired",
                message="Start the connection from your client again.",
            )
        client = pending.client
        return self.render(
            request,
            "consent.html",
            title="Allow access",
            request_id=pending.id,
            client_name=client.client_name or "A client",
            client_host=urlsplit(client.client_id or "").hostname or "",
            redirect_host=urlsplit(str(pending.params.redirect_uri)).netloc,
        )

    # -- JSON: setup --

    async def setup_options(self, request: Request) -> JSONResponse:
        body = await self._json(request)
        if body is None:
            return _err("bad request", 400)
        if self.passkeys.count() > 0 or not self.setup.active:
            return _err("setup is complete", 403)
        if wait := self.setup.retry_after():
            return _err(f"too many attempts, wait {int(wait) + 1} s", 429)
        if not self.setup.check(str(body.get("code") or "")):
            return _err("wrong setup code", 403)
        flow, options = self.passkeys.registration_options()
        self._setup_flows.add(flow)
        return JSONResponse({"flow": flow, "options": options})

    async def setup_verify(self, request: Request) -> JSONResponse:
        body = await self._json(request)
        if body is None:
            return _err("bad request", 400)
        flow = str(body.get("flow") or "")
        if flow not in self._setup_flows or self.passkeys.count() > 0:
            return _err("setup flow unknown", 403)
        self._setup_flows.discard(flow)
        try:
            self.passkeys.register(flow, body.get("credential") or {}, str(body.get("name") or ""))
        except PasskeyError as exc:
            return _err(str(exc), 400)
        self.setup.consume()
        log.info("first passkey registered; setup code invalidated")
        return self._login_response("/admin")

    # -- JSON: more passkeys (logged in) --

    async def add_options(self, request: Request) -> JSONResponse:
        body = await self._json(request)
        if body is None or not self.logged_in(request):
            return _err("login required", 403)
        if not self.csrf_ok(request, request.headers.get("x-csrf-token")):
            return _err("bad csrf token", 403)
        flow, options = self.passkeys.registration_options()
        return JSONResponse({"flow": flow, "options": options})

    async def add_verify(self, request: Request) -> JSONResponse:
        body = await self._json(request)
        if body is None or not self.logged_in(request):
            return _err("login required", 403)
        if not self.csrf_ok(request, request.headers.get("x-csrf-token")):
            return _err("bad csrf token", 403)
        try:
            self.passkeys.register(
                str(body.get("flow") or ""),
                body.get("credential") or {},
                str(body.get("name") or ""),
            )
        except PasskeyError as exc:
            return _err(str(exc), 400)
        return JSONResponse({"redirect": "/admin/passkeys"})

    # -- JSON: login --

    async def login_options(self, request: Request) -> JSONResponse:
        if await self._json(request) is None:
            return _err("bad request", 400)
        if self.passkeys.count() == 0:
            return _err("no passkey registered", 403)
        flow, options = self.passkeys.authentication_options()
        return JSONResponse({"flow": flow, "options": options})

    async def login_verify(self, request: Request) -> JSONResponse:
        body = await self._json(request)
        if body is None:
            return _err("bad request", 400)
        try:
            self.passkeys.authenticate(str(body.get("flow") or ""), body.get("credential") or {})
        except PasskeyError as exc:
            return _err(str(exc), 403)
        return self._login_response(_local(body.get("next")) or "/admin")

    # -- JSON: OAuth consent --

    async def consent_options(self, request: Request) -> JSONResponse:
        body = await self._json(request)
        if body is None or self.provider.pending(str(body.get("request") or "")) is None:
            return _err("request expired", 400)
        flow, options = self.passkeys.authentication_options()
        return JSONResponse({"flow": flow, "options": options})

    async def consent_verify(self, request: Request) -> JSONResponse:
        body = await self._json(request)
        if body is None:
            return _err("bad request", 400)
        try:
            self.passkeys.authenticate(str(body.get("flow") or ""), body.get("credential") or {})
        except PasskeyError as exc:
            return _err(str(exc), 403)
        try:
            redirect = self.provider.complete_authorization(str(body.get("request") or ""))
        except ValueError:
            return _err("request expired", 400)
        return JSONResponse({"redirect": redirect})

    async def consent_deny(self, request: Request) -> JSONResponse:
        body = await self._json(request)
        if body is None:
            return _err("bad request", 400)
        redirect = self.provider.deny(str(body.get("request") or ""))
        if redirect is None:
            return _err("request expired", 400)
        return JSONResponse({"redirect": redirect})

    def routes(self) -> list[Route | Mount]:
        return [
            Route("/", self.index),
            Route("/setup", self.setup_page),
            Route("/login", self.login_page),
            Route("/logout", self.logout, methods=["POST"]),
            Route("/oauth/consent", self.consent_page),
            Route("/auth/setup/options", self.setup_options, methods=["POST"]),
            Route("/auth/setup/verify", self.setup_verify, methods=["POST"]),
            Route("/auth/passkeys/options", self.add_options, methods=["POST"]),
            Route("/auth/passkeys/verify", self.add_verify, methods=["POST"]),
            Route("/auth/login/options", self.login_options, methods=["POST"]),
            Route("/auth/login/verify", self.login_verify, methods=["POST"]),
            Route("/oauth/consent/options", self.consent_options, methods=["POST"]),
            Route("/oauth/consent/verify", self.consent_verify, methods=["POST"]),
            Route("/oauth/consent/deny", self.consent_deny, methods=["POST"]),
            Mount("/static", app=StaticFiles(directory=HERE / "static"), name="static"),
        ]


def _err(message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _local(target: Any) -> str | None:
    """Only same-site relative paths are allowed as redirect targets."""
    if not isinstance(target, str) or not target.startswith("/") or target.startswith("//"):
        return None
    if "\\" in target:
        return None
    return target
