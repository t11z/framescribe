"""Authorization server provider for the MCP SDK.

Flow: the SDK validates the /authorize request (client, redirect URI, PKCE) and calls
``authorize``. We park the request and send the browser to our consent page, which
requires a passkey. After the passkey check the page calls ``complete_authorization``,
which issues a single-use code and redirects back to the client.

Tokens are opaque, stored hashed, bound to the canonical MCP URL as audience. Refresh
tokens rotate on every use; presenting a rotated refresh token again revokes the whole
authorization (token theft detection).
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from urllib.parse import urlencode

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    TokenError,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from ...config import AuthConfig
from .clients import Client, ClientRegistry
from .tokens import TokenStore

CODE_TTL = 300
PENDING_TTL = 600


@dataclass
class PendingAuthorization:
    id: str
    client: Client
    params: AuthorizationParams
    expires_at: float


class Provider:
    def __init__(
        self,
        cfg: AuthConfig,
        tokens: TokenStore,
        clients: ClientRegistry,
        resource: str,
        consent_path: str = "/oauth/consent",
    ) -> None:
        self.cfg = cfg
        self.tokens = tokens
        self.clients = clients
        self.resource = resource
        self.consent_path = consent_path
        self._pending: dict[str, PendingAuthorization] = {}

    # -- clients --

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return await self.clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        raise NotImplementedError("dynamic client registration is not offered")

    # -- authorization --

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        if params.resource and params.resource.rstrip("/") != self.resource.rstrip("/"):
            raise AuthorizeError(error="invalid_request", error_description="unknown resource")
        assert isinstance(client, Client)
        now = time.time()
        for key in [k for k, p in self._pending.items() if p.expires_at < now]:
            del self._pending[key]
        pending = PendingAuthorization(
            id=secrets.token_urlsafe(16), client=client, params=params, expires_at=now + PENDING_TTL
        )
        self._pending[pending.id] = pending
        return f"{self.consent_path}?{urlencode({'request': pending.id})}"

    def pending(self, request_id: str) -> PendingAuthorization | None:
        p = self._pending.get(request_id)
        if p is None or p.expires_at < time.time():
            return None
        return p

    def deny(self, request_id: str) -> str | None:
        p = self._pending.pop(request_id, None)
        if p is None:
            return None
        return _redirect(
            str(p.params.redirect_uri), {"error": "access_denied", "state": p.params.state}
        )

    def complete_authorization(self, request_id: str) -> str:
        """Called after a successful passkey check. Returns the redirect to the client."""
        p = self._pending.pop(request_id, None)
        if p is None or p.expires_at < time.time():
            raise ValueError("authorization request expired")
        family = secrets.token_urlsafe(12)
        code, _ = self.tokens.issue(
            "code",
            p.client.client_id or "",
            family,
            p.params.scopes or [],
            self.resource,
            CODE_TTL,
            data={
                "code_challenge": p.params.code_challenge,
                "redirect_uri": str(p.params.redirect_uri),
                "redirect_uri_provided_explicitly": p.params.redirect_uri_provided_explicitly,
            },
        )
        return _redirect(str(p.params.redirect_uri), {"code": code, "state": p.params.state})

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        row = self.tokens.load(authorization_code, "code")
        if row is None or row.client_id != client.client_id:
            return None
        if row.used_at is not None:
            # Code replay: revoke whatever was issued from it.
            self.tokens.revoke_family(row.family)
            return None
        return AuthorizationCode(
            code=authorization_code,
            scopes=row.scopes,
            expires_at=row.expires_at,
            client_id=row.client_id,
            code_challenge=row.data["code_challenge"],
            redirect_uri=row.data["redirect_uri"],
            redirect_uri_provided_explicitly=row.data["redirect_uri_provided_explicitly"],
            resource=row.resource,
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        row = self.tokens.load(authorization_code.code, "code")
        if row is None or not self.tokens.mark_used(authorization_code.code):
            raise TokenError(error="invalid_grant", error_description="code already used")
        return self._issue_pair(row.client_id, row.family, row.scopes)

    # -- refresh --

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        row = self.tokens.load(refresh_token, "refresh")
        if row is None or row.client_id != client.client_id:
            return None
        if row.used_at is not None:
            self.tokens.revoke_family(row.family)
            return None
        if row.expires_at < time.time():
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=row.client_id,
            scopes=row.scopes,
            expires_at=int(row.expires_at),
            resource=row.resource,
        )

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        row = self.tokens.load(refresh_token.token, "refresh")
        if row is None or not self.tokens.mark_used(refresh_token.token):
            if row is not None:
                self.tokens.revoke_family(row.family)
            raise TokenError(error="invalid_grant", error_description="refresh token invalid")
        return self._issue_pair(row.client_id, row.family, scopes or row.scopes)

    def _issue_pair(self, client_id: str, family: str, scopes: list[str]) -> OAuthToken:
        access_ttl = self.cfg.access_token_minutes * 60
        access, _ = self.tokens.issue(
            "access", client_id, family, scopes, self.resource, access_ttl
        )
        refresh, _ = self.tokens.issue(
            "refresh",
            client_id,
            family,
            scopes,
            self.resource,
            self.cfg.refresh_token_days * 86400,
        )
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=access_ttl,
            scope=" ".join(scopes) if scopes else None,
            refresh_token=refresh,
        )

    # -- access tokens --

    async def load_access_token(self, token: str) -> AccessToken | None:
        row = self.tokens.load(token, "access")
        if row is None or row.expires_at < time.time():
            return None
        return AccessToken(
            token=token,
            client_id=row.client_id,
            scopes=row.scopes,
            expires_at=int(row.expires_at),
            resource=row.resource,
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        kind = "access" if isinstance(token, AccessToken) else "refresh"
        row = self.tokens.load(token.token, kind)
        if row is not None:
            self.tokens.revoke_family(row.family)


def _redirect(base: str, params: dict[str, str | None]) -> str:
    query = urlencode({k: v for k, v in params.items() if v is not None})
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}{query}"
