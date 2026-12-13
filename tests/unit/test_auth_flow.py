import base64
import contextlib
import hashlib
import secrets
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from framescribe.config import AuthConfig, Settings
from framescribe.frontend.app import create_app
from framescribe.frontend.worker_client import WorkerClient

from .softauthn import SoftAuthenticator

PUBLIC = "https://fs.example.test"
CLIENT_ID = "https://claude.ai/oauth/mcp-oauth-client-metadata"
REDIRECT = "https://claude.ai/api/mcp/auth_callback"
ORIGIN = {"Origin": PUBLIC}


def cimd_transport():
    def handler(request):
        if str(request.url) == CLIENT_ID:
            return httpx.Response(
                200,
                json={
                    "client_id": CLIENT_ID,
                    "client_name": "Claude",
                    "redirect_uris": [REDIRECT, "https://evil.example/cb"],
                    "token_endpoint_auth_method": "none",
                    "grant_types": ["authorization_code", "refresh_token"],
                },
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def worker_transport():
    def handler(request):
        if request.url.path == "/health":
            return httpx.Response(
                200,
                json={
                    "egress_ok": True,
                    "egress_mode": "proxy",
                    "cache": {"entries": 0, "bytes": 0, "hits": 0, "misses": 0},
                    "busy_jobs": 0,
                },
            )
        return httpx.Response(200, json={"removed": 0})

    return httpx.MockTransport(handler)


@contextlib.asynccontextmanager
async def make_env(tmp_path):
    settings = Settings(public_url=PUBLIC, data_dir=tmp_path, auth=AuthConfig())
    app = create_app(settings, worker=WorkerClient(transport=worker_transport()))
    c = app.state.components
    c.provider.clients.http = httpx.AsyncClient(transport=cimd_transport())
    transport = httpx.ASGITransport(app=app, client=("10.9.8.7", 4444))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=transport, base_url=PUBLIC) as http:
            yield http, c


@pytest.fixture
def env(tmp_path):
    return lambda: make_env(tmp_path)


async def register_owner(http, c, authn):
    code = c.setup._code
    r = await http.post("/auth/setup/options", json={"code": code}, headers=ORIGIN)
    assert r.status_code == 200, r.text
    body = r.json()
    r = await http.post(
        "/auth/setup/verify",
        headers=ORIGIN,
        json={"flow": body["flow"], "credential": authn.create(body["options"]), "name": "test"},
    )
    assert r.status_code == 200, r.text
    return r


def pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )
    return verifier, challenge


async def authorize(http, c, authn, **extra):
    verifier, challenge = pkce()
    params = {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "st8",
        "resource": PUBLIC + "/mcp",
        **extra,
    }
    r = await http.get("/authorize", params=params)
    return r, verifier


async def consent(http, authn, location):
    request_id = parse_qs(urlsplit(location).query)["request"][0]
    page = await http.get(location)
    assert page.status_code == 200 and "Claude" in page.text
    r = await http.post("/oauth/consent/options", json={"request": request_id}, headers=ORIGIN)
    body = r.json()
    r = await http.post(
        "/oauth/consent/verify",
        headers=ORIGIN,
        json={
            "request": request_id,
            "flow": body["flow"],
            "credential": authn.get(body["options"]),
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["redirect"]


async def full_login(http, c):
    authn = SoftAuthenticator("fs.example.test", PUBLIC)
    await register_owner(http, c, authn)
    r, verifier = await authorize(http, c, authn)
    assert r.status_code == 302, r.text
    redirect = await consent(http, authn, r.headers["location"])
    q = parse_qs(urlsplit(redirect).query)
    assert redirect.startswith(REDIRECT) and q["state"] == ["st8"]
    r = await http.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": q["code"][0],
            "redirect_uri": REDIRECT,
            "client_id": CLIENT_ID,
            "code_verifier": verifier,
            "resource": PUBLIC + "/mcp",
        },
    )
    assert r.status_code == 200, r.text
    return authn, r.json(), q["code"][0], verifier


MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "MCP-Protocol-Version": "2025-11-25",
}


async def list_tools(http, token):
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"},
        },
    }
    headers = {**MCP_HEADERS, "Host": "fs.example.test"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return await http.post("/mcp", json=init, headers=headers)


async def test_metadata(env):
    async with env() as (http, c):
        meta = (await http.get("/.well-known/oauth-authorization-server")).json()
        assert meta["client_id_metadata_document_supported"] is True
        assert "none" in meta["token_endpoint_auth_methods_supported"]
        assert "client_credentials" not in meta["grant_types_supported"]
        prm = (await http.get("/.well-known/oauth-protected-resource/mcp")).json()
        assert prm["resource"] == PUBLIC + "/mcp"
        assert prm["authorization_servers"][0].rstrip("/") == meta["issuer"].rstrip("/")
        assert (await http.post("/register", json={})).status_code in (404, 405)


async def test_unauthenticated_mcp_gets_401_with_metadata(env):
    async with env() as (http, c):
        r = await list_tools(http, None)
        assert r.status_code == 401
        assert "resource_metadata=" in r.headers["www-authenticate"]


async def test_setup_code_checks(env):
    async with env() as (http, c):
        r = await http.post("/auth/setup/options", json={"code": "WRONG-CODE-XXXX"}, headers=ORIGIN)
        assert r.status_code == 403
        r = await http.post("/auth/setup/options", json={"code": c.setup._code}, headers=ORIGIN)
        assert r.status_code == 429  # throttled after a failure
        c.setup._blocked_until = 0
        r = await http.post(
            "/auth/setup/options",
            json={"code": c.setup._code},
            headers={"Origin": "https://evil.example"},
        )
        assert r.status_code == 400  # cross-origin
        authn = SoftAuthenticator("fs.example.test", PUBLIC)
        await register_owner(http, c, authn)
        assert not c.setup.active
        assert (await http.get("/setup")).status_code == 404
        r = await http.post("/auth/setup/options", json={"code": "x"}, headers=ORIGIN)
        assert r.status_code == 403
        assert (await http.get("/admin")).status_code == 200  # session cookie from setup


async def test_oauth_flow_and_tool_access(env):
    async with env() as (http, c):
        _, tokens, code, verifier = await full_login(http, c)
        assert tokens["token_type"].lower() == "bearer" and tokens["refresh_token"]
        r = await list_tools(http, tokens["access_token"])
        assert r.status_code == 200, r.text
        # code replay fails
        r = await http.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": REDIRECT,
                "client_id": CLIENT_ID,
                "code_verifier": verifier,
            },
        )
        assert r.status_code == 400


async def test_refresh_rotation_and_reuse_detection(env):
    async with env() as (http, c):
        _, tokens, _, _ = await full_login(http, c)
        old = tokens["refresh_token"]
        r = await http.post(
            "/token",
            data={"grant_type": "refresh_token", "refresh_token": old, "client_id": CLIENT_ID},
        )
        assert r.status_code == 200, r.text
        new = r.json()
        assert new["refresh_token"] != old
        r = await http.post(
            "/token",
            data={"grant_type": "refresh_token", "refresh_token": old, "client_id": CLIENT_ID},
        )
        assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
        # the whole authorization is revoked after reuse
        assert (await list_tools(http, new["access_token"])).status_code == 401


async def test_redirect_not_on_allowlist_rejected(env):
    async with env() as (http, c):
        authn = SoftAuthenticator("fs.example.test", PUBLIC)
        await register_owner(http, c, authn)
        r, _ = await authorize(http, c, authn, redirect_uri="https://evil.example/cb")
        assert r.status_code == 400 or "error" in r.headers.get("location", "")
        r, _ = await authorize(http, c, authn, resource="https://other.example/mcp")
        assert "error=invalid_request" in r.headers.get("location", "")


async def test_unknown_cimd_host_rejected(env):
    async with env() as (http, c):
        _, challenge = pkce()
        r = await http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": "https://evil.example/client.json",
                "redirect_uri": REDIRECT,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        assert r.status_code == 400


async def test_passkey_from_other_origin_rejected(env):
    async with env() as (http, c):
        authn = SoftAuthenticator("fs.example.test", PUBLIC)
        await register_owner(http, c, authn)
        r = await http.post("/auth/login/options", json={}, headers=ORIGIN)
        body = r.json()
        r = await http.post(
            "/auth/login/verify",
            headers=ORIGIN,
            json={
                "flow": body["flow"],
                "credential": authn.get(body["options"], origin="https://phish.example"),
            },
        )
        assert r.status_code == 403


async def test_gateway_client_credentials_and_static_token(env):
    async with env() as (http, c):
        cid, secret = c.gateways.create("client_credentials", "gw")
        meta = (await http.get("/.well-known/oauth-authorization-server")).json()
        assert "client_credentials" in meta["grant_types_supported"]
        r = await http.post(
            "/token", data={"grant_type": "client_credentials"}, auth=(cid, "wrong")
        )
        assert r.status_code == 401
        r = await http.post("/token", data={"grant_type": "client_credentials"}, auth=(cid, secret))
        assert r.status_code == 200 and "refresh_token" not in r.json()
        assert (await list_tools(http, r.json()["access_token"])).status_code == 200

        sid, static = c.gateways.create("static_token", "gw2", ["10.9.8.0/24"])
        assert (await list_tools(http, static)).status_code == 200
        c.gateways.delete(sid)
        assert (await list_tools(http, static)).status_code == 401
        _, other = c.gateways.create("static_token", "gw3", ["192.0.2.1/32"])
        assert (await list_tools(http, other)).status_code == 401


async def test_admin_requires_login_and_csrf(env):
    async with env() as (http, c):
        r = await http.get("/admin")
        assert r.status_code == 303 and r.headers["location"].startswith("/login")
        authn = SoftAuthenticator("fs.example.test", PUBLIC)
        await register_owner(http, c, authn)
        page = await http.get("/admin")
        assert "content-security-policy" in page.headers
        cookies = (
            "# Netscape HTTP Cookie File\n.tiktok.com\tTRUE\t/\tTRUE\t2000000000\tsid_tt\tabc\n"
        )
        r = await http.post(
            "/admin/connectors", data={"platform": "tiktok", "cookies": cookies, "csrf": "bad"}
        )
        assert (
            c.platform_sessions.get(
                __import__("framescribe.common.models", fromlist=["Platform"]).Platform.TIKTOK
            )
            is None
        )
        csrf = c.web.csrf(
            type("R", (), {"cookies": {"fs_session": http.cookies.get("fs_session")}})()
        )
        r = await http.post(
            "/admin/connectors", data={"platform": "tiktok", "cookies": cookies, "csrf": csrf}
        )
        assert r.status_code == 303
        from framescribe.common.models import Platform

        assert c.platform_sessions.get(Platform.TIKTOK).expires_at == 2000000000
        r = await http.post(
            "/admin/access",
            data={
                "action": "create_gateway",
                "kind": "client_credentials",
                "name": "x",
                "csrf": csrf,
            },
        )
        assert "fss_" in r.text


ADMIN_PAGES = [
    "/admin",
    "/admin/connectors",
    "/admin/connectors/new",
    "/admin/connectors/new?platform=tiktok",
    "/admin/clients",
    "/admin/limits",
    "/admin/passkeys",
    "/admin/gateway",
]


async def test_admin_pages_render_within_the_csp(env):
    from framescribe.common.models import Platform

    async with env() as (http, c):
        setup = await http.get("/setup")
        assert setup.status_code == 200 and "ts-scene" in setup.text
        await register_owner(http, c, SoftAuthenticator("fs.example.test", PUBLIC))
        csrf = c.web.csrf(
            type("R", (), {"cookies": {"fs_session": http.cookies.get("fs_session")}})()
        )
        c.platform_sessions.put(
            Platform.INSTAGRAM, ".instagram.com\tTRUE\t/\tTRUE\t1\tsessionid\tabc\n"
        )
        for path in ADMIN_PAGES:
            page = await http.get(path)
            assert page.status_code == 200, path
            # style-src and script-src are 'self': nothing inline may be needed.
            assert " style=" not in page.text and "<style" not in page.text, path
            assert "<script>" not in page.text and " onclick=" not in page.text, path
            assert 'data-tint="b"' in page.text and "/static/deepfield/bundle.css" in page.text
        dashboard = (await http.get("/admin")).text
        assert "Instagram: expired." in dashboard and "1 connector needs attention" in dashboard
        for asset in (
            "deepfield/tokens.css",
            "deepfield/scene.js",
            "vendor/three.min.js",
            "app.js",
        ):
            assert (await http.get(f"/static/{asset}")).status_code == 200, asset

        bad = await http.post(
            "/admin/connectors", data={"platform": "tiktok", "cookies": "nope", "csrf": csrf}
        )
        assert bad.status_code == 400 and 'data-start="3"' in bad.text
        assert c.platform_sessions.get(Platform.TIKTOK) is None
        gone = await http.post(
            "/admin/connectors", data={"platform": "instagram", "delete": "1", "csrf": csrf}
        )
        assert gone.status_code == 303 and c.platform_sessions.get(Platform.INSTAGRAM) is None


async def test_limits_override_and_reset_single_value(env):
    async with env() as (http, c):
        await register_owner(http, c, SoftAuthenticator("fs.example.test", PUBLIC))
        csrf = c.web.csrf(
            type("R", (), {"cookies": {"fs_session": http.cookies.get("fs_session")}})()
        )
        form = {"csrf": csrf, "frames_per_call": "4", "retention_hours": "24"}
        assert (await http.post("/admin/limits", data=form)).status_code == 303
        assert c.limits.overrides() == {"frames_per_call": 4, "retention_hours": 24}
        page = (await http.get("/admin/limits")).text
        assert page.count("Changed here") == 2 and "2 values differ" in page
        r = await http.post("/admin/limits", data={"csrf": csrf, "reset_one": "frames_per_call"})
        assert r.status_code == 303 and c.limits.overrides() == {"retention_hours": 24}
        r = await http.post("/admin/limits", data={"csrf": csrf, "frames_per_call": "many"})
        assert r.status_code == 400 and c.limits.overrides() == {"retention_hours": 24}
