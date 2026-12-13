"""gallery-dl plumbing for image posts (TikTok photo posts, Instagram image posts).

gallery-dl keeps its configuration in module-global state, so calls are serialised.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from ...common.errors import ErrorCode, FramescribeError
from .base import FetchContext

_lock = threading.Lock()
_IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "heic", "avif", "gif"}


@dataclass
class GalleryPost:
    post: dict[str, Any] = field(default_factory=dict)
    files: list[tuple[str, dict[str, Any]]] = field(default_factory=list)  # (url, kwdict)

    @property
    def images(self) -> list[tuple[str, dict[str, Any]]]:
        return [
            (u, kw)
            for u, kw in self.files
            if str(kw.get("extension", "")).lower() in _IMAGE_EXTS and not kw.get("video_url")
        ]


def _cookies_dict(netscape: str) -> dict[str, str]:
    """gallery-dl accepts a path or a dict; we keep the session in memory."""
    cookies: dict[str, str] = {}
    for line in netscape.splitlines():
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_") :]
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7:
            cookies[parts[5]] = parts[6].strip()
    return cookies


def extract(url: str, ctx: FetchContext, category: str) -> GalleryPost:
    from gallery_dl import config, exception, job  # imported lazily: heavy module
    from gallery_dl.extractor.message import Message

    with _lock:
        config.clear()
        config.set((), "proxy", ctx.proxy or None)
        config.set((), "timeout", ctx.socket_timeout)
        config.set((), "retries", 1)
        config.set((), "sleep-429", 0)
        if ctx.cookies:
            config.set(("extractor", category), "cookies", _cookies_dict(ctx.cookies))
        if category == "tiktok":
            config.set(("extractor", "tiktok"), "photos", True)
            config.set(("extractor", "tiktok"), "audio", False)
            config.set(("extractor", "tiktok"), "videos", False)
            config.set(("extractor", "tiktok"), "covers", False)
        if category == "instagram":
            config.set(("extractor", "instagram"), "videos", True)
        dj = job.DataJob(url, file=None)
        try:
            dj.run()
        finally:
            config.clear()

    exc = dj.exception
    if exc is not None:
        raise _classify(exc, exception, ctx)
    result = GalleryPost()
    for msg in dj.data:
        if msg[0] == Message.Directory:
            result.post = msg[-1]
        elif msg[0] == Message.Url:
            result.files.append((msg[1], msg[2]))
    if not result.files:
        raise FramescribeError(ErrorCode.UNAVAILABLE, "post has no media")
    return result


def _classify(exc: Exception, exception: Any, ctx: FetchContext) -> FramescribeError:
    if isinstance(exc, exception.NoExtractorError):
        return FramescribeError(ErrorCode.UNSUPPORTED_PLATFORM, "URL not supported")
    if isinstance(
        exc, exception.AuthRequired | exception.AuthenticationError | exception.AuthorizationError
    ):
        return FramescribeError(ErrorCode.LOGIN_REQUIRED, "platform requires a login session")
    if isinstance(exc, exception.NotFoundError):
        return FramescribeError(ErrorCode.UNAVAILABLE, "media is private, removed or blocked")
    if isinstance(exc, exception.HttpError):
        status = getattr(exc, "status", None)
        if status == 429:
            return FramescribeError(ErrorCode.RATE_LIMITED, "platform rate limit")
        if status in (404, 410):
            return FramescribeError(ErrorCode.UNAVAILABLE, f"HTTP {status}")
        if status in (401, 403):
            return FramescribeError(ErrorCode.LOGIN_REQUIRED, f"HTTP {status}")
        if ctx.proxy and "proxy" in str(exc).lower():
            return FramescribeError(ErrorCode.EGRESS_UNAVAILABLE, "egress proxy not reachable")
    return FramescribeError(ErrorCode.FETCH_FAILED, "platform fetch failed")


def published(post: dict[str, Any]) -> datetime | None:
    value = post.get("post_date") or post.get("date")
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, int | float):
        return datetime.fromtimestamp(value, tz=UTC)
    return None
