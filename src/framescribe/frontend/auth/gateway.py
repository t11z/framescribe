"""Non-interactive access for an AI/MCP gateway in front of the server.

Two standard ways, both created on the admin page and off until one exists:
- OAuth client credentials: client id + secret (shown once, stored hashed); the token
  endpoint issues short-lived access tokens without refresh token.
- A static bearer token, accepted only from configured networks (the gateway's address).
"""

from __future__ import annotations

import base64
import contextvars
import ipaddress
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

from mcp.server.auth.provider import AccessToken
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from ..db import Database
from .tokens import TokenStore, digest, safe_equal

client_ip: contextvars.ContextVar[str | None] = contextvars.ContextVar("client_ip", default=None)

CLIENT_CREDENTIALS = "client_credentials"
STATIC_TOKEN = "static_token"


class ClientIPMiddleware:
    """Expose the (proxy-resolved) client address to the token verifier."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            client = scope.get("client")
            token = client_ip.set(client[0] if client else None)
            try:
                await self.app(scope, receive, send)
            finally:
                client_ip.reset(token)
            return
        await self.app(scope, receive, send)


@dataclass
class GatewayAccess:
    id: str
    kind: str
    name: str
    allowed_networks: list[str]
    created_at: float
    rotated_at: float | None
    last_used_at: float | None


class GatewayStore:
    def __init__(self, db: Database, tokens: TokenStore, resource: str, token_minutes: int):
        self.db = db
        self.tokens = tokens
        self.resource = resource
        self.ttl = token_minutes * 60

    # -- management --

    def list(self) -> list[GatewayAccess]:
        rows = self.db.all("SELECT * FROM gateway_access ORDER BY created_at")
        return [
            GatewayAccess(
                r["id"],
                r["kind"],
                r["name"],
                json.loads(r["allowed_networks"] or "[]"),
                r["created_at"],
                r["rotated_at"],
                r["last_used_at"],
            )
            for r in rows
        ]

    def any_client_credentials(self) -> bool:
        return bool(self.db.one("SELECT 1 FROM gateway_access WHERE kind=?", (CLIENT_CREDENTIALS,)))

    def create(self, kind: str, name: str, networks: list[str] | None = None) -> tuple[str, str]:
        """Returns (id, secret). The secret is shown once."""
        if kind == STATIC_TOKEN:
            networks = [
                str(ipaddress.ip_network(n.strip(), strict=False))
                for n in networks or []
                if n.strip()
            ]
            if not networks:
                raise ValueError("a static token needs at least one allowed network")
        elif kind != CLIENT_CREDENTIALS:
            raise ValueError("unknown kind")
        access_id = "gw_" + secrets.token_hex(8)
        secret = ("fsg_" if kind == STATIC_TOKEN else "fss_") + secrets.token_urlsafe(32)
        self.db.execute(
            "INSERT INTO gateway_access (id, kind, name, secret_hash, allowed_networks, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                access_id,
                kind,
                name[:80] or kind,
                digest(secret),
                json.dumps(networks or []),
                time.time(),
            ),
        )
        return access_id, secret

    def rotate(self, access_id: str) -> str:
        row = self.db.one("SELECT kind FROM gateway_access WHERE id=?", (access_id,))
        if row is None:
            raise KeyError(access_id)
        secret = ("fsg_" if row["kind"] == STATIC_TOKEN else "fss_") + secrets.token_urlsafe(32)
        self.db.execute(
            "UPDATE gateway_access SET secret_hash=?, rotated_at=? WHERE id=?",
            (digest(secret), time.time(), access_id),
        )
        self.tokens.revoke_client(access_id)
        return secret

    def delete(self, access_id: str) -> None:
        self.db.execute("DELETE FROM gateway_access WHERE id=?", (access_id,))
        self.tokens.revoke_client(access_id)

    # -- verification --

    def _touch(self, access_id: str) -> None:
        self.db.execute(
            "UPDATE gateway_access SET last_used_at=? WHERE id=?", (time.time(), access_id)
        )

    def check_client(self, client_id: str, secret: str) -> bool:
        row = self.db.one(
            "SELECT secret_hash FROM gateway_access WHERE id=? AND kind=?",
            (client_id, CLIENT_CREDENTIALS),
        )
        return bool(row) and safe_equal(row["secret_hash"], digest(secret))

    def verify_static(self, token: str, ip: str | None) -> AccessToken | None:
        if not token.startswith("fsg_"):
            return None
        row = self.db.one(
            "SELECT * FROM gateway_access WHERE secret_hash=? AND kind=?",
            (digest(token), STATIC_TOKEN),
        )
        if row is None or ip is None:
            return None
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return None
        networks = [ipaddress.ip_network(n) for n in json.loads(row["allowed_networks"] or "[]")]
        if not any(addr in n for n in networks):
            return None
        self._touch(row["id"])
        return AccessToken(
            token=token, client_id=row["id"], scopes=[], expires_at=None, resource=self.resource
        )

    # -- token endpoint --

    async def token_response(self, request: Request, form: Any) -> JSONResponse:
        client_id, secret = _client_auth(request, form)
        if not client_id or not secret or not self.check_client(client_id, secret):
            return JSONResponse(
                {"error": "invalid_client", "error_description": "client authentication failed"},
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="framescribe"'},
            )
        resource = form.get("resource")
        if resource and str(resource).rstrip("/") != self.resource.rstrip("/"):
            return JSONResponse({"error": "invalid_target"}, status_code=400)
        token, _ = self.tokens.issue(
            "access", client_id, f"gw-{client_id}", [], self.resource, self.ttl
        )
        self._touch(client_id)
        return JSONResponse(
            {"access_token": token, "token_type": "Bearer", "expires_in": self.ttl},
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )


def _client_auth(request: Request, form: Any) -> tuple[str | None, str | None]:
    header = request.headers.get("Authorization", "")
    if header.startswith("Basic "):
        try:
            decoded = base64.b64decode(header[6:]).decode()
            cid, _, secret = decoded.partition(":")
            return unquote(cid), unquote(secret)
        except (ValueError, UnicodeDecodeError):
            return None, None
    cid = form.get("client_id")
    secret = form.get("client_secret")
    return (str(cid) if cid else None), (str(secret) if secret else None)
