"""Small HTTP helpers that always use the job's egress."""

from __future__ import annotations

import httpx

from ...common.errors import ErrorCode, FramescribeError
from .base import FetchContext

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def client(ctx: FetchContext, headers: dict[str, str] | None = None) -> httpx.Client:
    merged = {"User-Agent": USER_AGENT, **(headers or {})}
    return httpx.Client(
        proxy=ctx.proxy,
        timeout=ctx.socket_timeout,
        headers=merged,
        follow_redirects=True,
        trust_env=False,  # the egress is explicit; never fall back to the environment
    )


def _raise_for(exc: Exception, ctx: FetchContext) -> None:
    # With a proxy configured, a failed connect can only mean the proxy (or the home node
    # behind it) is gone; the proxy reports unreachable targets as HTTP errors instead.
    if isinstance(exc, httpx.ProxyError) or (
        ctx.proxy and isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout)
    ):
        raise FramescribeError(ErrorCode.EGRESS_UNAVAILABLE, "egress proxy not reachable") from exc
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status == 429:
            raise FramescribeError(ErrorCode.RATE_LIMITED, "platform rate limit") from exc
        if status in (401, 403):
            raise FramescribeError(ErrorCode.LOGIN_REQUIRED, f"HTTP {status}") from exc
        if status in (404, 410):
            raise FramescribeError(ErrorCode.UNAVAILABLE, f"HTTP {status}") from exc
    raise FramescribeError(ErrorCode.FETCH_FAILED, type(exc).__name__) from exc


def get_bytes(
    url: str, ctx: FetchContext, headers: dict[str, str] | None = None, max_bytes: int = 50_000_000
) -> bytes:
    try:
        with client(ctx, headers) as c, c.stream("GET", url) as resp:
            resp.raise_for_status()
            chunks = []
            size = 0
            for chunk in resp.iter_bytes():
                size += len(chunk)
                if size > max_bytes:
                    raise FramescribeError(ErrorCode.TOO_LONG, "file exceeds size limit")
                chunks.append(chunk)
            return b"".join(chunks)
    except FramescribeError:
        raise
    except Exception as exc:
        _raise_for(exc, ctx)
        raise  # unreachable


def get_text(url: str, ctx: FetchContext, headers: dict[str, str] | None = None) -> str:
    return get_bytes(url, ctx, headers, max_bytes=20_000_000).decode("utf-8", "replace")
