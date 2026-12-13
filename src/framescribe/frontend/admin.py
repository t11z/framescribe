"""Admin pages behind the passkey login: dashboard, connectors, clients and settings."""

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
from .store import AUTH_COOKIES, validate_cookies

if TYPE_CHECKING:
    from .app import Components

LIMIT_GROUPS: list[tuple[str, str, list[tuple[str, str, str]]]] = [
    (
        "Storage",
        "How long fetched media stays on this server.",
        [("retention_hours", "Retention", "h")],
    ),
    (
        "Media",
        "What the worker is allowed to download.",
        [
            ("max_duration_seconds", "Maximum media duration", "s"),
            ("max_video_height", "Video height for downloads", "px"),
        ],
    ),
    (
        "Responses",
        "How much a single tool call returns to the client.",
        [
            ("transcript_max_chars", "Transcript characters per response", "chars"),
            ("processing_threshold_seconds", "Wait before answering 'processing'", "s"),
            ("frames_per_call", "Frames per call", ""),
            ("frame_max_edge", "Frame edge length", "px"),
            ("images_per_response", "Images in fetch_media", ""),
        ],
    ),
    (
        "Rate limits",
        "Protects the platforms and your accounts.",
        [
            ("tool_calls_per_minute", "Tool calls per minute", ""),
            ("fetches_per_platform_per_hour", "Fetches per platform per hour", ""),
        ],
    ),
]
LIMIT_KEYS = [key for _, _, fields in LIMIT_GROUPS for key, _, _ in fields]
SESSION_WARN_DAYS = 7

# Per platform: display name, cookie domain, when a connector is needed.
PLATFORM_INFO: dict[Platform, tuple[str, str, str]] = {
    Platform.YOUTUBE: ("YouTube", "youtube.com", "Optional, public videos work without"),
    Platform.INSTAGRAM: ("Instagram", "instagram.com", "Needed for most reels and posts"),
    Platform.TIKTOK: ("TikTok", "tiktok.com", "Needed for photo posts and most videos"),
}
# state -> (status kind, word, action, hint for the dashboard)
STATES: dict[str, tuple[str, str, str, str]] = {
    "missing": ("neutral", "Not connected", "Connect", ""),
    "valid": ("ok", "Connected", "Renew", ""),
    "soon": ("accent", "Expires soon", "Renew", ""),
    "expired": (
        "alert",
        "Expired",
        "Reconnect",
        "The session ran out. Fetches that need a login fail until you import a new one.",
    ),
    "rejected": (
        "alert",
        "Rejected by platform",
        "Reconnect",
        "The platform no longer accepts the session. Import a new one.",
    ),
}
PAGES: dict[str, str] = {
    "dashboard": "Dashboard",
    "connectors": "Connectors",
    "clients": "Clients",
    "limits": "Limits",
    "passkeys": "Passkeys",
    "gateway": "Gateway access",
}


def _fmt(ts: float | None) -> str:
    if not ts:
        return "-"
    return datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%d %H:%M UTC")


def _plural(n: int, unit: str) -> str:
    return f"{n} {unit}" if n == 1 or unit in ("min", "h") else f"{n} {unit}s"


def _when(ts: float | None, now: float) -> dict[str, str] | None:
    """A point in time as relative words plus the absolute UTC time for the tooltip."""
    if not ts:
        return None
    delta = abs(ts - now)
    if delta < 60:
        span = ""
    elif delta < 3600:
        span = _plural(int(delta // 60), "min")
    elif delta < 2 * 86400:
        span = _plural(int(delta // 3600), "h")
    else:
        span = _plural(int(delta // 86400), "day")
    rel = "just now" if not span else f"in {span}" if ts > now else f"{span} ago"
    return {"rel": rel, "abs": _fmt(ts)}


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

    def _connectors(self, now: float) -> list[dict[str, Any]]:
        canaries = self.c.service.canary_results()
        rows = []
        for platform in Platform:
            s = self.c.platform_sessions.get(platform)
            state = "missing"
            if s:
                state = "valid"
                if s.expires_at and s.expires_at < now:
                    state = "expired"
                elif s.expires_at and s.expires_at < now + SESSION_WARN_DAYS * 86400:
                    state = "soon"
                if s.last_error == "login_required" and (s.last_error_at or 0) > (
                    s.last_success_at or 0
                ):
                    state = "rejected"
            label, host, need = PLATFORM_INFO[platform]
            kind, word, action, hint = STATES[state]
            check = canaries.get(platform.value)
            rows.append(
                {
                    "platform": platform.value,
                    "label": label,
                    "host": host,
                    "need": need,
                    "state": state,
                    "kind": kind,
                    "word": word,
                    "action": action,
                    "hint": hint,
                    "connected": s is not None,
                    "expires": _when(s.expires_at, now) if s else None,
                    "last_success": _when(s.last_success_at, now) if s else None,
                    "last_error": s.last_error if s else None,
                    "last_error_at": _when(s.last_error_at, now) if s else None,
                    "canary": {
                        "ok": check["ok"],
                        "word": ("Passed" if check["ok"] else f"Failed: {check['error']}")
                        + f" · {_when(check['checked_at'], now)['rel']}",  # type: ignore[index]
                    }
                    if check
                    else None,
                }
            )
        return rows

    async def _render(
        self,
        request: Request,
        page: str,
        template: str | None = None,
        status: int = 200,
        **extra: Any,
    ) -> Response:
        """One context for all admin pages: the shell shows connector and worker state."""
        c = self.c
        connectors = self._connectors(time.time())
        health = await c.worker.health()
        limits = c.limits.limits()
        overrides = c.limits.overrides()
        defaults = c.settings.limits
        groups = [
            {
                "title": title,
                "text": text,
                "fields": [
                    {
                        "key": key,
                        "label": label,
                        "unit": unit,
                        "value": f"{getattr(limits, key):g}",
                        "default": f"{getattr(defaults, key):g}",
                        "changed": key in overrides,
                    }
                    for key, label, unit in fields
                ],
            }
            for title, text, fields in LIMIT_GROUPS
        ]
        ctx: dict[str, Any] = {
            "title": PAGES[page],
            "active": page,
            "crumbs": [("framescribe", "/admin"), (PAGES[page], f"/admin/{page}")],
            "connectors": connectors,
            "connected": sum(1 for s in connectors if s["connected"]),
            "attention": sum(1 for s in connectors if s["kind"] == "alert"),
            "health": health,
            "cache_mb": round(health.cache["bytes"] / 1048576) if health else 0,
            "counts": c.service.store.counts(),
            "retention_hours": f"{limits.retention_hours:g}",
            "limit_groups": groups,
            "changed_count": len(overrides),
            "grants": [
                {**g, "since": _fmt(g["since"]), "until": _fmt(g["until"])}
                for g in c.tokens.grants()
            ],
            "gateways": [
                {**g.__dict__, "created": _fmt(g.created_at), "last_used": _fmt(g.last_used_at)}
                for g in c.gateways.list()
            ],
            "passkeys": [
                {
                    "id": p.credential_id,
                    "name": p.name,
                    "created": _fmt(p.created_at),
                    "last_used": _fmt(p.last_used_at),
                }
                for p in c.passkeys.list()
            ],
            "mcp_url": c.settings.mcp_url,
        }
        ctx.update(extra)
        return c.web.render(request, template or f"{page}.html", status=status, **ctx)

    def _view(self, page: str) -> Any:
        async def view(request: Request) -> Response:
            if denied := self._guard(request):
                return denied
            return await self._render(request, page)

        return view

    async def connectors(self, request: Request) -> Response:
        if denied := self._guard(request):
            return denied
        saved = request.query_params.get("saved")
        now = time.time()
        row = next(
            (s for s in self._connectors(now) if s["platform"] == saved and s["connected"]), None
        )
        return await self._render(request, "connectors", saved=row)

    async def _wizard(
        self, request: Request, platform: str | None, step: int = 1, status: int = 200, **extra: Any
    ) -> Response:
        rows = self._connectors(time.time())
        chosen = next((s for s in rows if s["platform"] == platform), None)
        if chosen is None:  # default to the one that needs attention, else the first unconnected
            chosen = next(
                (s for s in rows if s["kind"] == "alert"),
                next(
                    (s for s in rows if not s["connected"] and s["platform"] != "youtube"), rows[0]
                ),
            )
        return await self._render(
            request,
            "connectors",
            "connect.html",
            status=status,
            title="Connect a platform",
            crumbs=[
                ("framescribe", "/admin"),
                ("Connectors", "/admin/connectors"),
                ("Connect a platform", ""),
            ],
            chosen=chosen,
            step=step,
            auth_cookies=sorted(AUTH_COOKIES),
            **extra,
        )

    async def connect(self, request: Request) -> Response:
        if denied := self._guard(request):
            return denied
        platform = request.query_params.get("platform")
        known = platform in {p.value for p in Platform}
        return await self._wizard(request, platform, step=2 if known else 1)

    async def save_connector(self, request: Request) -> Response:
        if denied := self._guard(request):
            return denied
        form = await self._form(request)
        if form is None:
            return RedirectResponse("/admin/connectors", status_code=303)
        try:
            platform = Platform(str(form.get("platform")))
        except ValueError:
            return await self._wizard(request, None, status=400, error="Choose a platform.")
        if form.get("delete"):
            self.c.platform_sessions.delete(platform)
            return RedirectResponse("/admin/connectors", status_code=303)
        upload = form.get("file")
        text = str(form.get("cookies") or "")
        if upload is not None and hasattr(upload, "read"):
            data = await upload.read()
            if data:
                text = data.decode("utf-8", "replace")
        try:
            self.c.platform_sessions.put(platform, validate_cookies(text))
        except ValueError:
            return await self._wizard(
                request,
                platform.value,
                step=3,
                status=400,
                error="That is not a Netscape cookies.txt export. Export the file again as "
                "described in step 2 and upload it unchanged.",
            )
        return RedirectResponse(f"/admin/connectors?saved={platform.value}", status_code=303)

    async def save_limits(self, request: Request) -> Response:
        if denied := self._guard(request):
            return denied
        form = await self._form(request)
        if form is None:
            return RedirectResponse("/admin/limits", status_code=303)
        if form.get("reset"):
            self.c.limits.set_overrides({})
            return RedirectResponse("/admin/limits", status_code=303)
        if (one := str(form.get("reset_one") or "")) in LIMIT_KEYS:
            kept = {k: v for k, v in self.c.limits.overrides().items() if k != one}
            self.c.limits.set_overrides(kept)
            return RedirectResponse("/admin/limits", status_code=303)
        values: dict[str, Any] = {}
        for key in LIMIT_KEYS:
            raw = str(form.get(key) or "").strip()
            if raw:
                values[key] = raw
        try:
            Limits.model_validate({**self.c.settings.limits.model_dump(), **values})
            self.c.limits.set_overrides(values)
        except ValueError:
            return await self._render(
                request, "limits", status=400, error="Limits must be numbers. Nothing was saved."
            )
        return RedirectResponse("/admin/limits", status_code=303)

    async def access(self, request: Request) -> Response:
        if denied := self._guard(request):
            return denied
        form = await self._form(request)
        if form is None:
            return RedirectResponse("/admin", status_code=303)
        action = str(form.get("action") or "")
        gw = self.c.gateways
        page = {"revoke_grant": "clients", "delete_passkey": "passkeys"}.get(action, "gateway")
        try:
            if action == "revoke_grant":
                self.c.tokens.revoke_family(str(form.get("family")))
            elif action in ("create_gateway", "rotate_gateway"):
                if action == "create_gateway":
                    kind = str(form.get("kind"))
                    networks = str(form.get("networks") or "").replace(",", " ").split()
                    access_id, secret = gw.create(kind, str(form.get("name") or ""), networks)
                else:
                    access_id = str(form.get("id"))
                    secret = gw.rotate(access_id)
                    kind = next((g.kind for g in gw.list() if g.id == access_id), "")
                return await self._render(
                    request,
                    "gateway",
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
            return await self._render(request, page, status=400, error=str(exc))
        return RedirectResponse(f"/admin/{page}", status_code=303)

    def routes(self) -> list[Route]:
        return [
            Route("/admin", self._view("dashboard")),
            Route("/admin/connectors", self.connectors),
            Route("/admin/connectors", self.save_connector, methods=["POST"]),
            Route("/admin/connectors/new", self.connect),
            Route("/admin/clients", self._view("clients")),
            Route("/admin/limits", self._view("limits")),
            Route("/admin/limits", self.save_limits, methods=["POST"]),
            Route("/admin/passkeys", self._view("passkeys")),
            Route("/admin/gateway", self._view("gateway")),
            Route("/admin/access", self.access, methods=["POST"]),
        ]


__all__ = ["CLIENT_CREDENTIALS", "STATIC_TOKEN", "Admin"]
