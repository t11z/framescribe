"""Opaque tokens stored as SHA-256 hashes."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any

from ..db import Database

PREFIX = {"code": "fsc_", "access": "fsa_", "refresh": "fsr_"}


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token(kind: str) -> str:
    return PREFIX.get(kind, "fs_") + secrets.token_urlsafe(32)


def safe_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


@dataclass
class TokenRow:
    token: str  # the presented token (not stored)
    kind: str
    client_id: str
    family: str
    scopes: list[str]
    resource: str | None
    data: dict[str, Any]
    expires_at: float
    used_at: float | None


class TokenStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    def issue(
        self,
        kind: str,
        client_id: str,
        family: str,
        scopes: list[str],
        resource: str | None,
        ttl_seconds: float,
        data: dict[str, Any] | None = None,
    ) -> tuple[str, float]:
        token = new_token(kind)
        expires = time.time() + ttl_seconds
        self.db.execute(
            "INSERT INTO oauth_tokens (token_hash, kind, client_id, family, scopes, resource, "
            "data, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                digest(token),
                kind,
                client_id,
                family,
                " ".join(scopes),
                resource,
                json.dumps(data or {}),
                time.time(),
                expires,
            ),
        )
        return token, expires

    def load(self, token: str, kind: str) -> TokenRow | None:
        row = self.db.one(
            "SELECT * FROM oauth_tokens WHERE token_hash=? AND kind=?", (digest(token), kind)
        )
        if row is None:
            return None
        return TokenRow(
            token=token,
            kind=row["kind"],
            client_id=row["client_id"],
            family=row["family"],
            scopes=[s for s in row["scopes"].split(" ") if s],
            resource=row["resource"],
            data=json.loads(row["data"] or "{}"),
            expires_at=row["expires_at"],
            used_at=row["used_at"],
        )

    def mark_used(self, token: str) -> bool:
        """Atomically mark a code or refresh token as used. False if it already was."""
        cur = self.db.execute(
            "UPDATE oauth_tokens SET used_at=? WHERE token_hash=? AND used_at IS NULL",
            (time.time(), digest(token)),
        )
        return cur.rowcount == 1

    def delete(self, token: str) -> None:
        self.db.execute("DELETE FROM oauth_tokens WHERE token_hash=?", (digest(token),))

    def revoke_family(self, family: str) -> None:
        self.db.execute("DELETE FROM oauth_tokens WHERE family=?", (family,))

    def revoke_client(self, client_id: str) -> int:
        return self.db.execute("DELETE FROM oauth_tokens WHERE client_id=?", (client_id,)).rowcount

    def revoke_all(self) -> None:
        self.db.execute("DELETE FROM oauth_tokens")

    def purge_expired(self) -> int:
        return self.db.execute(
            "DELETE FROM oauth_tokens WHERE expires_at < ?", (time.time(),)
        ).rowcount

    def grants(self) -> list[dict[str, Any]]:
        """Active authorizations per family, for the admin page."""
        rows = self.db.all(
            "SELECT family, client_id, MIN(created_at) AS since, MAX(expires_at) AS until, "
            "SUM(kind='access') AS access, SUM(kind='refresh' AND used_at IS NULL) AS refresh "
            "FROM oauth_tokens WHERE kind != 'code' AND expires_at > ? "
            "GROUP BY family, client_id ORDER BY since DESC",
            (time.time(),),
        )
        return [dict(r) for r in rows]


class AuthState:
    """Small key/value store for auth bookkeeping."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def get(self, key: str) -> str | None:
        row = self.db.one("SELECT value FROM auth_state WHERE key=?", (key,))
        return row["value"] if row else None

    def set(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO auth_state (key, value) VALUES (?, ?)", (key, value)
        )


class WebSessions:
    COOKIE = "fs_session"

    def __init__(self, db: Database, ttl_hours: float) -> None:
        self.db = db
        self.ttl = ttl_hours * 3600

    def create(self) -> str:
        token = secrets.token_urlsafe(32)
        now = time.time()
        self.db.execute(
            "INSERT INTO web_sessions (token_hash, created_at, expires_at) VALUES (?, ?, ?)",
            (digest(token), now, now + self.ttl),
        )
        return token

    def valid(self, token: str | None) -> bool:
        if not token:
            return False
        row = self.db.one(
            "SELECT expires_at FROM web_sessions WHERE token_hash=?", (digest(token),)
        )
        return bool(row and row["expires_at"] > time.time())

    def delete(self, token: str | None) -> None:
        if token:
            self.db.execute("DELETE FROM web_sessions WHERE token_hash=?", (digest(token),))

    def delete_all(self) -> None:
        self.db.execute("DELETE FROM web_sessions")
