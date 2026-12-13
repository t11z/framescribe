"""Error codes shared by worker, frontend and tool responses.

The codes are part of the public tool interface (see the spec, section "Tool-Schnittstelle").
"""

from __future__ import annotations

from enum import StrEnum


class ErrorCode(StrEnum):
    UNSUPPORTED_PLATFORM = "unsupported_platform"
    UNAVAILABLE = "unavailable"
    LOGIN_REQUIRED = "login_required"
    EGRESS_UNAVAILABLE = "egress_unavailable"
    TOO_LONG = "too_long"
    RATE_LIMITED = "rate_limited"
    # Not part of the documented set: anything we could not classify.
    FETCH_FAILED = "fetch_failed"
    INVALID_REQUEST = "invalid_request"
    NOT_FOUND = "not_found"


class FramescribeError(Exception):
    """An error with a stable code that can be handed to the client."""

    def __init__(self, code: ErrorCode, message: str = "") -> None:
        super().__init__(message or code.value)
        self.code = code
        self.message = message or code.value

    def __repr__(self) -> str:
        return f"FramescribeError({self.code.value!r}, {self.message!r})"
