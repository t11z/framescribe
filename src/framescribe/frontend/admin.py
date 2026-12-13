"""Admin page behind the passkey login: platform sessions, status, limits, access."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from ..common.models import Platform
from ..config import Limits
from .auth.gateway import CLIENT_CREDENTIALS, STATIC_TOKEN
from .auth.passkeys import PasskeyError
from .store import validate_cookies

if TYPE_CHECKING:
    from .app import Components

LIMIT_FIELDS: list[tuple[str, str]] = [
    ("retention_hours", "Retention (hours)"),
    ("max_duration_seconds", "Maximum media duration (seconds)"),
    ("transcript_max_chars", "Transcript characters per response"),
    ("processing_threshold_seconds", "Wait before answering 'processing' (seconds)"),
    ("frames_per_call", "Frames per call"),
    ("frame_max_edge", "Frame edge length (px)"),
    ("images_per_response", "Images in fetch_media"),
    ("max_video_height", "Video height for downloads (px)"),
    ("tool_calls_per_minute", "Tool calls per minute"),
    ("fetches_per_platform_per_hour", "Fetches per platform per hour"),
]
SESSION_WARN_DAYS = 7


def _fmt(ts: float | None) -> str:
    if not ts:
        return "-"
    return datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%d %H:%M UTC")


class Admin:
    def __init__(self, c: Components) -> None:
        self.c = c

    def _guard(self, request: Request) -> Response | None:
        if not self.c.web.logged_in(request):
            return RedirectResponse(f"/login?next={request.url.path}", status_code=303)
        return None

    async def _form(self, request: Request) -> dict[str, Any] | None:
        form = await request.form()
        if not self.c.web.csrf_ok(request, str(form.get("csrf") or "")):
            return None
        return dict(form)

    async def page(self, request: Request, **extra: Any) -> Response:
        if denied := self._guard(request):
            return denied
        c = self.c
        now = time.time()
        sessions = []
        for platform in Platform:
            s = c.platform_sessions.get(platform)
            state = "missing"
            if s:
                state = "valid"
                if s.expires_at and s.expires_at < now:
                    state = "expired"
                elif s.expires_at and s.expires_at < now + SESSION_WARN_DAYS * 86400:
                    state = "expires soon"
                if s.last_error == "login_required" and (s.last_error_at or 0) > (
                    s.last_success_at or 0
                ):
                    state = "rejected by platform"
            sessions.append(
                {
                    "platform": platform.value,
                    "state": state,
                    "updated": _fmt(s.updated_at) if s else "-",
                    "expires": _fmt(s.expires_at) if s else "-",
                    "last_success": _fmt(s.last_success_at) if s else "-",
                    "last_error": f"{s.last_error} ({_fmt(s.last_error_at)})"
                    if s and s.last_error
                    else "-",
                }
            )
        canaries = c.service.canary_results()
        for row in sessions:
            check = canaries.get(row["platform"])
            row["canary"] = (
                ("ok" if check["ok"] else check["error"]) + f" ({_fmt(check['checked_at'])})"
                if check
                else "-"
            )
        health = await c.worker.health()
        limits = c.limits.limits()
        overrides = c.limits.overrides()
        html = c.web.render(
            request,
            "admin.html",
            title="Admin",
            sessions=sessions,
            health=health,
            counts=c.service.store.counts(),
            limit_fields=[
                (key, label, getattr(limits, key), key in overrides) for key, label in LIMIT_FIELDS
            ],
            grants=[
                {**g, "since": _fmt(g["since"]), "until": _fmt(g["until"])}
                for g in c.tokens.grants()
            ],
            gateways=[
                {**g.__dict__, "created": _fmt(g.created_at), "last_used": _fmt(g.last_used_at)}
                for g in c.gateways.list()
            ],
            passkeys=[
                {
                    "id": p.credential_id,
                    "name": p.name,
                    "created": _fmt(p.created_at),
                    "last_used": _fmt(p.last_used_at),
                }
                for p in c.passkeys.list()
            ],
            mcp_url=c.settings.mcp_url,
            **extra,
        )
        return html

    async def save_session(self, request: Request) -> Response:
        if denied := self._guard(request):
            return denied
        form = await self._form(request)
        if form is None:
            return RedirectResponse("/admin", status_code=303)
        try:
            platform = Platform(str(form.get("platform")))
        except ValueError:
            return await self.page(request, error="Unknown platform.")
        upload = form.get("file")
        text = str(form.get("cookies") or "")
        if upload is not None and hasattr(upload, "read"):
            data = await upload.read()
            if data:
                text = data.decode("utf-8", "replace")
        if form.get("delete"):
            self.c.platform_sessions.delete(platform)
            return RedirectResponse("/admin#sessions", status_code=303)
        try:
            self.c.platform_sessions.put(platform, validate_cookies(text))
        except ValueError as exc:
            return await self.page(request, error=f"{platform.value}: {exc}.")
        return RedirectResponse("/admin#sessions", status_code=303)

    async def save_limits(self, request: Request) -> Response:
        if denied := self._guard(request):
            return denied
        form = await self._form(request)
        if form is None:
            return RedirectResponse("/admin", status_code=303)
        if form.get("reset"):
            self.c.limits.set_overrides({})
            return RedirectResponse("/admin#limits", status_code=303)
        values: dict[str, Any] = {}
        for key, _ in LIMIT_FIELDS:
            raw = str(form.get(key) or "").strip()
            if raw:
                values[key] = raw
        try:
            Limits.model_validate({**self.c.settings.limits.model_dump(), **values})
            self.c.limits.set_overrides(values)
        except ValueError:
            return await self.page(request, error="Limits must be numbers.")
        return RedirectResponse("/admin#limits", status_code=303)

    async def access(self, request: Request) -> Response:
        if denied := self._guard(request):
            return denied
        form = await self._form(request)
        if form is None:
            return RedirectResponse("/admin", status_code=303)
        action = str(form.get("action") or "")
        gw = self.c.gateways
        try:
            if action == "revoke_grant":
                self.c.tokens.revoke_family(str(form.get("family")))
            elif action == "create_gateway":
                kind = str(form.get("kind"))
                networks = str(form.get("networks") or "").replace(",", " ").split()
                access_id, secret = gw.create(kind, str(form.get("name") or ""), networks)
                return await self.page(
                    request,
                    new_secret={
                        "id": access_id,
                        "secret": secret,
                        "kind": kind,
                        "token_url": self.c.settings.public_url.rstrip("/") + "/token",
                    },
                )
            elif action == "rotate_gateway":
                access_id = str(form.get("id"))
                secret = gw.rotate(access_id)
                kind = next((g.kind for g in gw.list() if g.id == access_id), "")
                return await self.page(
                    request,
                    new_secret={
                        "id": access_id,
                        "secret": secret,
                        "kind": kind,
                        "token_url": self.c.settings.public_url.rstrip("/") + "/token",
                    },
                )
            elif action == "delete_gateway":
                gw.delete(str(form.get("id")))
            elif action == "delete_passkey":
                self.c.passkeys.delete(str(form.get("id")))
        except (ValueError, KeyError, PasskeyError) as exc:
            return await self.page(request, error=str(exc))
        return RedirectResponse("/admin#access", status_code=303)

    def routes(self) -> list[Route]:
        return [
            Route("/admin", self.page),
            Route("/admin/sessions", self.save_session, methods=["POST"]),
            Route("/admin/limits", self.save_limits, methods=["POST"]),
            Route("/admin/access", self.access, methods=["POST"]),
        ]


__all__ = ["CLIENT_CREDENTIALS", "STATIC_TOKEN", "Admin"]
