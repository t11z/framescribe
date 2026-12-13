"""Passkey registration and login (WebAuthn), plus the one-time setup code.

The setup code exists only in memory, is printed to the log at start while no passkey is
registered, is valid for exactly one registration, and failed attempts are throttled.
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any

from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.exceptions import InvalidAuthenticationResponse, InvalidRegistrationResponse
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from ..db import Database
from .tokens import AuthState, safe_equal

log = logging.getLogger("framescribe.auth")

CHALLENGE_TTL = 300
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


class PasskeyError(Exception):
    pass


@dataclass
class Passkey:
    credential_id: str
    public_key: bytes
    sign_count: int
    transports: list[str]
    name: str
    created_at: float
    last_used_at: float | None


class SetupCode:
    """One-time code for the first passkey. Memory only."""

    MAX_FAILURES = 20

    def __init__(self, clock=time.monotonic) -> None:  # type: ignore[no-untyped-def]
        self.clock = clock
        self._code: str | None = None
        self._failures = 0
        self._blocked_until = 0.0
        self._lock = threading.Lock()

    def issue(self) -> str:
        raw = "".join(secrets.choice(_ALPHABET) for _ in range(12))
        with self._lock:
            self._code = f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"
            self._failures = 0
            self._blocked_until = 0.0
            return self._code

    @property
    def active(self) -> bool:
        return self._code is not None

    def retry_after(self) -> float:
        return max(0.0, self._blocked_until - self.clock())

    def check(self, candidate: str) -> bool:
        """Validate without consuming. Throttles: 2^n seconds after n failures."""
        normalized = candidate.strip().upper().replace(" ", "")
        with self._lock:
            if self._code is None or self._failures >= self.MAX_FAILURES:
                return False
            if self.clock() < self._blocked_until:
                return False
            if safe_equal(normalized, self._code):
                return True
            self._failures += 1
            self._blocked_until = self.clock() + min(2**self._failures, 600)
            if self._failures >= self.MAX_FAILURES:
                log.warning(
                    "setup code locked after %d failures; restart to get a new one", self._failures
                )
            return False

    def consume(self) -> None:
        with self._lock:
            self._code = None


class PasskeyManager:
    def __init__(self, db: Database, rp_id: str, origin: str, rp_name: str = "framescribe"):
        self.db = db
        self.rp_id = rp_id
        self.origin = origin
        self.rp_name = rp_name
        self.state = AuthState(db)
        self._challenges: dict[str, tuple[str, bytes, float]] = {}  # flow -> (kind, chal, exp)
        self._lock = threading.Lock()

    # -- storage --

    def list(self) -> list[Passkey]:
        rows = self.db.all("SELECT * FROM passkeys ORDER BY created_at")
        return [
            Passkey(
                r["credential_id"],
                bytes(r["public_key"]),
                r["sign_count"],
                json.loads(r["transports"] or "[]"),
                r["name"],
                r["created_at"],
                r["last_used_at"],
            )
            for r in rows
        ]

    def count(self) -> int:
        row = self.db.one("SELECT COUNT(*) AS n FROM passkeys")
        return int(row["n"]) if row else 0

    def delete(self, credential_id: str) -> bool:
        if self.count() <= 1:
            raise PasskeyError("the last passkey cannot be removed")
        cur = self.db.execute("DELETE FROM passkeys WHERE credential_id=?", (credential_id,))
        return cur.rowcount == 1

    def delete_all(self) -> None:
        self.db.execute("DELETE FROM passkeys")

    def _user_id(self) -> bytes:
        value = self.state.get("webauthn_user_id")
        if value is None:
            value = bytes_to_base64url(secrets.token_bytes(16))
            self.state.set("webauthn_user_id", value)
        return base64url_to_bytes(value)

    # -- challenges --

    def _remember(self, kind: str, challenge: bytes) -> str:
        flow = secrets.token_urlsafe(16)
        now = time.time()
        with self._lock:
            for k in [k for k, v in self._challenges.items() if v[2] < now]:
                del self._challenges[k]
            self._challenges[flow] = (kind, challenge, now + CHALLENGE_TTL)
        return flow

    def _take(self, flow: str, kind: str) -> bytes:
        with self._lock:
            entry = self._challenges.pop(flow, None)
        if entry is None or entry[0] != kind or entry[2] < time.time():
            raise PasskeyError("unknown or expired ceremony")
        return entry[1]

    # -- registration --

    def registration_options(self) -> tuple[str, dict[str, Any]]:
        options = generate_registration_options(
            rp_id=self.rp_id,
            rp_name=self.rp_name,
            user_id=self._user_id(),
            user_name="owner",
            user_display_name="framescribe owner",
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,
                user_verification=UserVerificationRequirement.REQUIRED,
            ),
            exclude_credentials=[
                PublicKeyCredentialDescriptor(id=base64url_to_bytes(p.credential_id))
                for p in self.list()
            ],
        )
        flow = self._remember("register", options.challenge)
        return flow, json.loads(options_to_json(options))

    def register(self, flow: str, credential: dict[str, Any], name: str) -> Passkey:
        challenge = self._take(flow, "register")
        try:
            verified = verify_registration_response(
                credential=credential,
                expected_challenge=challenge,
                expected_rp_id=self.rp_id,
                expected_origin=self.origin,
                require_user_verification=True,
            )
        except InvalidRegistrationResponse as exc:
            raise PasskeyError("registration failed") from exc
        credential_id = bytes_to_base64url(verified.credential_id)
        transports = (credential.get("response") or {}).get("transports") or []
        now = time.time()
        self.db.execute(
            "INSERT INTO passkeys (credential_id, public_key, sign_count, transports, name, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                credential_id,
                verified.credential_public_key,
                verified.sign_count,
                json.dumps(transports),
                (name or "passkey")[:60],
                now,
            ),
        )
        return Passkey(
            credential_id,
            verified.credential_public_key,
            verified.sign_count,
            transports,
            name,
            now,
            None,
        )

    # -- authentication --

    def authentication_options(self) -> tuple[str, dict[str, Any]]:
        options = generate_authentication_options(
            rp_id=self.rp_id,
            allow_credentials=[
                PublicKeyCredentialDescriptor(id=base64url_to_bytes(p.credential_id))
                for p in self.list()
            ],
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        flow = self._remember("authenticate", options.challenge)
        return flow, json.loads(options_to_json(options))

    def authenticate(self, flow: str, credential: dict[str, Any]) -> Passkey:
        challenge = self._take(flow, "authenticate")
        credential_id = str(credential.get("id") or credential.get("rawId") or "")
        row = self.db.one("SELECT * FROM passkeys WHERE credential_id=?", (credential_id,))
        if row is None:
            raise PasskeyError("unknown passkey")
        try:
            verified = verify_authentication_response(
                credential=credential,
                expected_challenge=challenge,
                expected_rp_id=self.rp_id,
                expected_origin=self.origin,
                credential_public_key=bytes(row["public_key"]),
                credential_current_sign_count=row["sign_count"],
                require_user_verification=True,
            )
        except InvalidAuthenticationResponse as exc:
            raise PasskeyError("authentication failed") from exc
        self.db.execute(
            "UPDATE passkeys SET sign_count=?, last_used_at=? WHERE credential_id=?",
            (verified.new_sign_count, time.time(), credential_id),
        )
        return Passkey(
            credential_id,
            bytes(row["public_key"]),
            verified.new_sign_count,
            [],
            row["name"],
            row["created_at"],
            time.time(),
        )
