"""Assemble the frontend: MCP endpoint, authorization server, pages, background tasks."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from urllib.parse import urlsplit

from mcp.server.auth.handlers.token import TokenHandler
from mcp.server.auth.middleware.client_auth import ClientAuthenticator
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.routes import create_auth_routes
from mcp.server.auth.settings import AuthSettings, RevocationOptions
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Mount, Route

from ..common.models import Platform
from ..config import Settings, load_settings
from .auth.clients import ClientRegistry
from .auth.gateway import ClientIPMiddleware, GatewayStore, client_ip
from .auth.passkeys import PasskeyManager, SetupCode
from .auth.provider import Provider
from .auth.tokens import AuthState, TokenStore, WebSessions
from .db import Database
from .mcp_server import build_mcp
from .service import MediaService
from .store import MediaStore, SessionStore, SettingsStore
from .web import SecurityHeaders, WebAuth
from .worker_client import WorkerClient

log = logging.getLogger("framescribe")


class Verifier:
    """Accepts OAuth access tokens and, from allowed networks, static gateway tokens."""

    def __init__(self, provider: Provider, gateways: GatewayStore) -> None:
        self.provider = provider
        self.gateways = gateways

    async def verify_token(self, token: str) -> AccessToken | None:
        if token.startswith("fsg_"):
            return self.gateways.verify_static(token, client_ip.get())
        return await self.provider.load_access_token(token)


@dataclass
class Components:
    settings: Settings
    db: Database
    service: MediaService
    passkeys: PasskeyManager
    setup: SetupCode
    provider: Provider
    gateways: GatewayStore
    tokens: TokenStore
    sessions: WebSessions
    platform_sessions: SessionStore
    limits: SettingsStore
    worker: WorkerClient
    web: WebAuth


def build_components(settings: Settings, worker: WorkerClient | None = None) -> Components:
    db = Database(settings.data_dir / "framescribe.db")
    tokens = TokenStore(db)
    sessions = WebSessions(db, settings.auth.web_session_hours)
    state = AuthState(db)
    parts = urlsplit(settings.public_url)
    origin = f"{parts.scheme}://{parts.netloc}"
    passkeys = PasskeyManager(db, settings.auth.rp_id or parts.hostname or "localhost", origin)

    if settings.auth.reset and state.get("reset_marker") != settings.auth.reset:
        passkeys.delete_all()
        tokens.revoke_all()
        sessions.delete_all()
        state.set("reset_marker", settings.auth.reset)
        log.warning("auth reset applied: passkeys, tokens and sessions deleted")

    setup = SetupCode()
    if passkeys.count() == 0:
        code = setup.issue()
        log.warning(
            "No passkey registered. Open %s/setup and enter the setup code %s "
            "(valid until the first passkey is registered; a restart issues a new one).",
            settings.public_url.rstrip("/"),
            code,
        )

    provider = Provider(settings.auth, tokens, ClientRegistry(settings.auth), settings.mcp_url)
    gateways = GatewayStore(db, tokens, settings.mcp_url, settings.auth.access_token_minutes)
    worker = worker or WorkerClient(
        settings.worker.socket, timeout=settings.worker.job_timeout_seconds
    )
    limits = SettingsStore(db, settings.limits)
    platform_sessions = SessionStore(db)
    service = MediaService(MediaStore(db), limits, platform_sessions, worker)
    web = WebAuth(settings.public_url, passkeys, setup, sessions, provider)
    return Components(
        settings,
        db,
        service,
        passkeys,
        setup,
        provider,
        gateways,
        tokens,
        sessions,
        platform_sessions,
        limits,
        worker,
        web,
    )


def _issuer(settings: Settings) -> AnyHttpUrl:
    return AnyHttpUrl(settings.public_url.rstrip("/"))


def as_metadata(settings: Settings, gateways: GatewayStore) -> dict:
    issuer = str(_issuer(settings))
    base = issuer.rstrip("/")
    grants = ["authorization_code", "refresh_token"]
    if gateways.any_client_credentials():
        grants.append("client_credentials")
    return {
        "issuer": issuer,
        "authorization_endpoint": f"{base}/authorize",
        "token_endpoint": f"{base}/token",
        "revocation_endpoint": f"{base}/revoke",
        "response_types_supported": ["code"],
        "grant_types_supported": grants,
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": [
            "none",
            "client_secret_basic",
            "client_secret_post",
        ],
        "revocation_endpoint_auth_methods_supported": ["none"],
        "client_id_metadata_document_supported": True,
    }


def create_app(settings: Settings | None = None, worker: WorkerClient | None = None) -> Starlette:
    settings = settings or load_settings()
    c = build_components(settings, worker)
    issuer = _issuer(settings)
    verifier = Verifier(c.provider, c.gateways)

    mcp = build_mcp(
        c.service,
        auth=AuthSettings(
            issuer_url=issuer,
            resource_server_url=AnyHttpUrl(settings.mcp_url),
            validate_token_resource=True,
            revocation_options=RevocationOptions(enabled=True),
        ),
        token_verifier=verifier,
    )
    public = urlsplit(settings.public_url)
    hosts = [public.netloc, *settings.extra_hosts]
    mcp_app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=hosts,
            allowed_origins=[f"{public.scheme}://{public.netloc}"],
        ),
    )

    # Authorization server routes from the SDK, minus the ones we replace.
    sdk_routes = create_auth_routes(
        provider=c.provider,  # type: ignore[arg-type]
        issuer_url=issuer,
        revocation_options=RevocationOptions(enabled=True),
    )
    kept: list[BaseRoute] = [
        r
        for r in sdk_routes
        if isinstance(r, Route)
        and r.path not in ("/.well-known/oauth-authorization-server", "/token")
    ]
    token_handler = TokenHandler(c.provider, ClientAuthenticator(c.provider))  # type: ignore[arg-type]

    async def metadata(request: Request) -> Response:
        return JSONResponse(
            as_metadata(settings, c.gateways), headers={"Access-Control-Allow-Origin": "*"}
        )

    async def token(request: Request) -> Response:
        form = await request.form()
        if form.get("grant_type") == "client_credentials":
            return await c.gateways.token_response(request, form)
        return await token_handler.handle(request)

    async def health(request: Request) -> Response:
        return JSONResponse({"status": "ok"})

    @asynccontextmanager
    async def lifespan(app: Starlette):  # type: ignore[no-untyped-def]
        async def housekeeping() -> None:
            while True:
                await asyncio.sleep(300)
                try:
                    await c.service.sweep_expired()
                    c.tokens.purge_expired()
                except Exception:
                    log.exception("housekeeping failed")

        async def canaries() -> None:
            if not settings.canary_urls:
                return
            await asyncio.sleep(120)
            while True:
                for name, url in settings.canary_urls.items():
                    try:
                        await c.service.run_canary(Platform(name), url)
                    except Exception:
                        log.exception("canary failed")
                await asyncio.sleep(settings.canary_interval_hours * 3600)

        task = asyncio.create_task(housekeeping())
        canary_task = asyncio.create_task(canaries())
        try:
            async with mcp_app.router.lifespan_context(mcp_app):
                yield
        finally:
            for t in (task, canary_task):
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await t
            await c.worker.aclose()

    from .admin import Admin

    admin = Admin(c)
    routes: list[BaseRoute] = [
        Route("/.well-known/oauth-authorization-server", metadata, methods=["GET"]),
        Route("/token", token, methods=["POST"]),
        Route("/healthz", health),
        *kept,
        *c.web.routes(),
        *admin.routes(),
        Mount("/", app=mcp_app),
    ]
    app = Starlette(
        routes=routes,
        lifespan=lifespan,
        middleware=[Middleware(ClientIPMiddleware), Middleware(SecurityHeaders)],
    )
    app.state.components = c
    return app


def main() -> None:
    import uvicorn

    settings = load_settings()
    logging.basicConfig(
        level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    uvicorn.run(
        create_app(settings),
        host=settings.listen_host,
        port=settings.listen_port,
        proxy_headers=True,
        forwarded_allow_ips=",".join(settings.auth.trusted_proxies),
        access_log=False,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
