"""Recognise supported platform URLs.

The frontend uses this to reject anything that is not a supported platform before a job
is created (SSRF guard, spec section "Sicherheit"). The worker uses it to pick an adapter.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

from .errors import ErrorCode, FramescribeError
from .models import Platform

# Hosts a user may paste. Delivery hosts (CDNs) are not listed here; they belong to the
# egress allowlist, which is configuration.
_INPUT_HOSTS: dict[Platform, tuple[str, ...]] = {
    Platform.YOUTUBE: ("youtube.com", "youtu.be", "youtube-nocookie.com"),
    Platform.INSTAGRAM: ("instagram.com", "instagr.am"),
    Platform.TIKTOK: ("tiktok.com",),
}

_TIKTOK_PHOTO = re.compile(r"/@[^/]+/photo/(\d+)")
_TIKTOK_VIDEO = re.compile(r"/@[^/]+/video/(\d+)")
_TIKTOK_SHORT_HOSTS = ("vm.tiktok.com", "vt.tiktok.com")
_INSTAGRAM_POST = re.compile(r"^/(?:[^/]+/)?(p|reel|reels|tv)/([A-Za-z0-9_-]+)")
_YOUTUBE_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


@dataclass(frozen=True)
class PlatformUrl:
    platform: Platform
    url: str  # normalised URL handed to the fetchers
    hint: str | None = None  # "photo" for TikTok photo posts, None otherwise
    short_link: bool = False  # needs a redirect before the kind is known


def host_matches(host: str, suffix: str) -> bool:
    host = host.lower().rstrip(".")
    return host == suffix or host.endswith("." + suffix)


def classify_url(raw: str) -> PlatformUrl:
    """Map a pasted URL to a platform, or raise ``unsupported_platform``."""
    raw = raw.strip()
    if not raw.lower().startswith(("http://", "https://")):
        raw = "https://" + raw
    try:
        parts = urlsplit(raw)
    except ValueError as exc:
        raise FramescribeError(ErrorCode.UNSUPPORTED_PLATFORM, "not a valid URL") from exc
    host = (parts.hostname or "").lower()
    if parts.username or parts.password or parts.port not in (None, 80, 443):
        raise FramescribeError(ErrorCode.UNSUPPORTED_PLATFORM, "URL with credentials or port")

    platform = next(
        (p for p, suffixes in _INPUT_HOSTS.items() if any(host_matches(host, s) for s in suffixes)),
        None,
    )
    if platform is None:
        raise FramescribeError(ErrorCode.UNSUPPORTED_PLATFORM, f"host {host!r} is not supported")

    url = urlunsplit(("https", host, parts.path or "/", parts.query, ""))
    if platform is Platform.YOUTUBE:
        return PlatformUrl(platform, _normalise_youtube(host, parts.path, parts.query) or url)
    if platform is Platform.TIKTOK:
        if host in _TIKTOK_SHORT_HOSTS:
            return PlatformUrl(platform, url, short_link=True)
        if _TIKTOK_PHOTO.search(parts.path):
            return PlatformUrl(platform, url.split("?")[0], hint="photo")
        if _TIKTOK_VIDEO.search(parts.path):
            return PlatformUrl(platform, url.split("?")[0])
        if parts.path.startswith("/t/"):
            return PlatformUrl(platform, url, short_link=True)
        raise FramescribeError(ErrorCode.UNSUPPORTED_PLATFORM, "TikTok URL is not a post")
    # Instagram
    if m := _INSTAGRAM_POST.match(parts.path):
        kind, code = m.groups()
        kind = "reel" if kind == "reels" else kind
        return PlatformUrl(platform, f"https://www.instagram.com/{kind}/{code}/")
    raise FramescribeError(ErrorCode.UNSUPPORTED_PLATFORM, "Instagram URL is not a post")


def _normalise_youtube(host: str, path: str, query: str) -> str | None:
    video_id: str | None = None
    if host_matches(host, "youtu.be"):
        video_id = path.strip("/").split("/")[0]
    elif path.startswith(("/shorts/", "/live/", "/embed/", "/v/")):
        video_id = path.split("/")[2] if len(path.split("/")) > 2 else None
    elif path == "/watch":
        for pair in query.split("&"):
            key, _, value = pair.partition("=")
            if key == "v":
                video_id = value
    if video_id and _YOUTUBE_ID.match(video_id):
        return f"https://www.youtube.com/watch?v={video_id}"
    raise FramescribeError(ErrorCode.UNSUPPORTED_PLATFORM, "YouTube URL is not a single video")
