"""OAuth clients: Client ID Metadata Documents (CIMD) only, no dynamic registration.

A client's ``client_id`` is an https URL on an allowed host. The server fetches the
document there, checks that it names itself, and accepts only redirect URIs that are on
the operator's allowlist (or loopback, if enabled).
"""

from __future__ import annotations

import ipaddress
import logging
import time
from urllib.parse import urlsplit

import httpx
from mcp.shared.auth import InvalidRedirectUriError, OAuthClientInformationFull
from pydantic import AnyUrl

from ...common.platforms import host_matches
from ...config import AuthConfig

log = logging.getLogger("framescribe.auth")

MAX_DOCUMENT_BYTES = 64 * 1024
CACHE_SECONDS = 3600


def is_loopback_redirect(uri: str) -> bool:
    parts = urlsplit(uri)
    if parts.scheme != "http" or not parts.hostname:
        return False
    if parts.hostname == "localhost":
        return True
    try:
        return ipaddress.ip_address(parts.hostname).is_loopback
    except ValueError:
        return False


def _strip_port(uri: str) -> str:
    parts = urlsplit(uri)
    return f"{parts.scheme}://{parts.hostname}{parts.path}?{parts.query}"


class Client(OAuthClientInformationFull):
    """Redirect check per RFC 8252: loopback redirects match regardless of port."""

    allow_loopback: bool = False

    def validate_redirect_uri(self, redirect_uri: AnyUrl | None) -> AnyUrl:
        if redirect_uri is None:
            return super().validate_redirect_uri(redirect_uri)
        registered = [str(u) for u in self.redirect_uris or []]
        candidate = str(redirect_uri)
        if candidate in registered:
            return redirect_uri
        if (
            self.allow_loopback
            and is_loopback_redirect(candidate)
            and any(
                is_loopback_redirect(r) and _strip_port(r) == _strip_port(candidate)
                for r in registered
            )
        ):
            return redirect_uri
        raise InvalidRedirectUriError(f"Redirect URI '{redirect_uri}' not registered for client")

    def validate_scope(self, requested_scope: str | None) -> list[str] | None:
        # One user, one resource: scopes carry no meaning here.
        return requested_scope.split(" ") if requested_scope else None


class ClientRegistry:
    def __init__(self, cfg: AuthConfig, http: httpx.AsyncClient | None = None) -> None:
        self.cfg = cfg
        self.http = http or httpx.AsyncClient(timeout=5, follow_redirects=False)
        self._cache: dict[str, tuple[float, Client | None]] = {}

    def host_allowed(self, client_id: str) -> bool:
        parts = urlsplit(client_id)
        return (
            parts.scheme == "https"
            and bool(parts.hostname)
            and parts.port in (None, 443)
            and not parts.username
            and not parts.fragment
            and any(host_matches(parts.hostname or "", h) for h in self.cfg.cimd_hosts)
        )

    def redirect_allowed(self, uri: str) -> bool:
        if uri in self.cfg.redirect_uris:
            return True
        return self.cfg.allow_loopback_redirects and is_loopback_redirect(uri)

    async def get(self, client_id: str) -> Client | None:
        if not self.host_allowed(client_id):
            return None
        cached = self._cache.get(client_id)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        client = await self._fetch(client_id)
        self._cache[client_id] = (time.monotonic() + (CACHE_SECONDS if client else 60), client)
        return client

    async def _fetch(self, client_id: str) -> Client | None:
        try:
            async with self.http.stream(
                "GET", client_id, headers={"Accept": "application/json"}
            ) as r:
                if r.status_code != 200:
                    log.warning("client metadata document: HTTP %s", r.status_code)
                    return None
                body = b""
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_DOCUMENT_BYTES:
                        log.warning("client metadata document too large")
                        return None
        except httpx.HTTPError as exc:
            log.warning("client metadata document not reachable: %s", type(exc).__name__)
            return None
        try:
            doc = OAuthClientInformationFull.model_validate_json(body)
        except ValueError:
            log.warning("client metadata document invalid")
            return None
        if doc.client_id != client_id:
            log.warning("client metadata document names another client_id")
            return None
        if doc.token_endpoint_auth_method not in (None, "none"):
            log.warning("client metadata document requests secret-based auth")
            return None
        redirects = [str(u) for u in doc.redirect_uris or []]
        allowed = [u for u in redirects if self.redirect_allowed(u)]
        if not allowed:
            log.warning("client metadata document has no allowed redirect URI")
            return None
        return Client(
            client_id=client_id,
            client_name=doc.client_name,
            client_uri=doc.client_uri,
            redirect_uris=[AnyUrl(u) for u in allowed],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            token_endpoint_auth_method="none",
            allow_loopback=self.cfg.allow_loopback_redirects,
        )
