"""Shared yt-dlp plumbing: options, stream selection, downloads, error mapping."""

from __future__ import annotations

import copy
import io
import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import yt_dlp
from yt_dlp.networking.exceptions import HTTPError, ProxyError, TransportError
from yt_dlp.utils import DownloadError, GeoRestrictedError

from ...common.errors import ErrorCode, FramescribeError
from ...common.models import MediaKind
from .base import FetchAdapter, FetchContext, ProbeResult, StreamRef, metadata_from_info
from .subtitles import choose_track

log = logging.getLogger(__name__)


# Only the probe CLI turns this on; the service never logs yt-dlp output.
VERBOSE = False


class _SilentLogger:
    """yt-dlp messages may contain URLs and titles; operational logs must not (spec)."""

    def debug(self, msg: str) -> None:
        if VERBOSE:
            log.debug(msg)

    def info(self, msg: str) -> None:
        if VERBOSE:
            log.info(msg)

    def warning(self, msg: str) -> None:
        if VERBOSE:
            log.warning(msg)

    def error(self, msg: str) -> None:
        if VERBOSE:
            log.error(msg)


def base_options(ctx: FetchContext, **extra: Any) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": _SilentLogger(),
        # An empty string disables proxies; never inherit them from the environment.
        "proxy": ctx.proxy or "",
        "socket_timeout": ctx.socket_timeout,
        "retries": 2,
        "fragment_retries": 2,
        "extractor_retries": 1,
        "noplaylist": False,
        "js_runtimes": ctx.js_runtimes,
        "cachedir": False,
        "paths": {"home": str(ctx.workdir), "temp": str(ctx.workdir)},
        "outtmpl": {"default": "%(id)s.%(ext)s"},
        "overwrites": True,
    }
    if ctx.cookies:
        opts["cookiefile"] = io.StringIO(ctx.cookies)
    opts.update(extra)
    return opts


# The extraction only needs the format list; stream selection happens in select_streams.
# A merge selection (video+audio) here leaves state in the info dict that makes a later
# re-processing for download fail on YouTube (HTTP 403), so select a single format.
EXTRACT_FORMAT = "ba/b/bv*"


def extract(url: str, ctx: FetchContext, **extra: Any) -> dict[str, Any]:
    opts = base_options(ctx, format=EXTRACT_FORMAT)
    opts.update(extra)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except DownloadError as exc:
        raise classify_error(exc, ctx) from exc
    if not info:
        raise FramescribeError(ErrorCode.UNAVAILABLE, "no media information")
    return info


def download_info(info: dict[str, Any], ctx: FetchContext, fmt: str) -> Path:
    """Download one format selection for an already extracted info dict.

    Re-uses the extraction, so the platform page is not requested again; only the media
    URLs are fetched (and they are bound to the egress IP that resolved them). If the
    platform rejects the re-used URLs, the page is extracted once more and downloaded in
    the same pass.
    """
    opts = base_options(ctx, format=fmt)
    if ctx.max_filesize:
        opts["max_filesize"] = ctx.max_filesize
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            result = ydl.process_ie_result(copy.deepcopy(info), download=True)
    except DownloadError as exc:
        error = classify_error(exc, ctx)
        page = info.get("webpage_url") or info.get("original_url")
        if error.code not in (ErrorCode.FETCH_FAILED, ErrorCode.UNAVAILABLE) or not page:
            raise error from exc
        log.info("re-using the extraction failed (%s), extracting again", error.code.value)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                result = ydl.extract_info(page, download=True)
        except DownloadError as exc2:
            raise classify_error(exc2, ctx) from exc2
    downloads = (result or {}).get("requested_downloads") or []
    for d in downloads:
        path = d.get("filepath") or d.get("_filename")
        if path and Path(path).exists():
            return Path(path)
    raise FramescribeError(ErrorCode.TOO_LONG, "download skipped, file larger than the limit")


_STORYBOARD = re.compile(r"storyboard", re.I)
_DIRECT_PROTOCOLS = ("https", "http")
_PLAYLIST_PROTOCOLS = ("m3u8_native", "m3u8")


def _expiry(url: str) -> float | None:
    try:
        qs = parse_qs(urlsplit(url).query)
    except ValueError:
        return None
    for key in ("expire", "x-expires", "oe"):
        if key in qs:
            value = qs[key][0]
            try:
                return float(int(value, 16) if key == "oe" else int(value))
            except ValueError:
                return None
    return None


_COOKIE_ATTRS = {"domain", "path", "secure", "expires", "version", "httponly", "max-age"}


def cookie_header(serialized: str | None) -> str | None:
    """Turn yt-dlp's per-format ``cookies`` field into a ``Cookie`` request header.

    yt-dlp serializes the cookies a stream URL needs (TikTok binds its CDN URLs to them)
    as ``name=value; Domain=...; Path=...``. ffmpeg does not share yt-dlp's cookie jar,
    so the pairs have to travel as a header.
    """
    if not serialized:
        return None
    pairs = []
    for part in serialized.split(";"):
        name, sep, value = part.strip().partition("=")
        if not name or name.lower() in _COOKIE_ATTRS or not sep:
            continue
        if len(value) >= 2 and value[0] == value[-1] == '"':
            # The serializer quotes values with special characters; the jar sends them
            # unquoted, and the CDN only accepts that form.
            value = value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        pairs.append(f"{name}={value}")
    return "; ".join(pairs) or None


def _ref(f: dict[str, Any], info: dict[str, Any]) -> StreamRef:
    headers = dict(f.get("http_headers") or info.get("http_headers") or {})
    if cookie := cookie_header(f.get("cookies") or info.get("cookies")):
        headers["Cookie"] = cookie
    return StreamRef(
        url=f["url"],
        headers=headers,
        has_video=f.get("vcodec") not in (None, "none") or f.get("video_ext") not in (None, "none"),
        has_audio=f.get("acodec") not in (None, "none"),
        expires_at=_expiry(f["url"]),
        filesize=f.get("filesize") or f.get("filesize_approx"),
        available_at=_number(f.get("available_at")),
    )


def _number(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _usable(f: dict[str, Any]) -> bool:
    if not f.get("url") or f.get("ext") == "mhtml":
        return False
    if _STORYBOARD.search(str(f.get("format_note") or "")):
        return False
    proto = str(f.get("protocol") or "https").split("+")[0]
    return proto in _DIRECT_PROTOCOLS + _PLAYLIST_PROTOCOLS


def _proto_rank(f: dict[str, Any]) -> int:
    proto = str(f.get("protocol") or "https")
    return 1 if proto in _DIRECT_PROTOCOLS else 0


def _has_video(f: dict[str, Any]) -> bool:
    vcodec = f.get("vcodec")
    if vcodec == "none":
        return False
    return vcodec is not None or bool(f.get("height")) or f.get("video_ext") not in (None, "none")


def _has_audio(f: dict[str, Any]) -> bool:
    acodec = f.get("acodec")
    if acodec == "none":
        return False
    # Unknown codec on a combined file (common on TikTok/Instagram): assume audio is present.
    return acodec is not None or (f.get("vcodec") is None and f.get("audio_ext") != "none")


def select_streams(
    info: dict[str, Any], max_height: int
) -> tuple[StreamRef | None, StreamRef | None, StreamRef | None]:
    """Return (video stream for frames, audio stream, combined stream).

    The video stream is the best format with video at or below ``max_height``. The
    audio stream is the best audio-only format, falling back to the combined one.
    """
    formats = [f for f in (info.get("formats") or []) if _usable(f)]
    if not formats and info.get("url"):
        formats = [info]

    def height(f: dict[str, Any]) -> int:
        return int(f.get("height") or 0)

    def short_edge(f: dict[str, Any]) -> int:
        # The cap is a quality level (720p), so it applies to the short edge: portrait
        # videos are 720x1280 and must not be ruled out by their height.
        w, h = int(f.get("width") or 0), int(f.get("height") or 0)
        return min(w, h) if w and h else h

    def unknown_or_marked(f: dict[str, Any]) -> bool:
        note = f"{f.get('format_id') or ''} {f.get('format_note') or ''}".lower()
        return not short_edge(f) or "watermark" in note

    with_video = [f for f in formats if _has_video(f)]
    preferred = [f for f in with_video if not unknown_or_marked(f)] or with_video
    capped = [f for f in preferred if short_edge(f) <= max_height]
    if not capped:  # everything is above the cap: take the smallest
        capped = sorted(preferred, key=short_edge)[:1]

    def rank(f: dict[str, Any]) -> tuple:
        return (_proto_rank(f), short_edge(f), f.get("tbr") or 0)

    video = max(capped, key=rank, default=None)

    combined_candidates = [f for f in capped if _has_audio(f)]
    combined = max(combined_candidates, key=rank, default=None)

    audio_only = [f for f in formats if _has_audio(f) and not _has_video(f)]
    audio = (
        max(
            audio_only,
            key=lambda f: (_proto_rank(f), f.get("abr") or f.get("tbr") or 0),
            default=None,
        )
        or combined
    )

    return (
        _ref(video, info) if video else None,
        _ref(audio, info) if audio else None,
        _ref(combined, info) if combined else None,
    )


def original_language(info: dict[str, Any]) -> str | None:
    """Declared language, else the language of the original audio track, else the only
    untranslated caption track."""
    if info.get("language"):
        return info["language"]
    audio = [
        f
        for f in info.get("formats") or []
        if f.get("language") and _has_audio(f) and f.get("language_preference") is not None
    ]
    originals = [f for f in audio if "original" in str(f.get("format_note") or "").lower()]
    if originals:
        return originals[0]["language"]
    if audio:
        best = max(audio, key=lambda f: f["language_preference"])
        if all(
            f["language"] == best["language"]
            for f in audio
            if f["language_preference"] == best["language_preference"]
        ):
            return best["language"]
    orig = [k for k in info.get("automatic_captions") or {} if k.endswith("-orig")]
    if len(orig) == 1:
        return orig[0].removesuffix("-orig")
    return None


def video_probe(
    info: dict[str, Any], adapter: FetchAdapter, source_url: str, ctx: FetchContext
) -> ProbeResult:
    meta = metadata_from_info(info, adapter.platform, source_url, MediaKind.VIDEO)
    video, audio, combined = select_streams(info, ctx.max_height)
    if not video and not audio:
        raise FramescribeError(ErrorCode.UNAVAILABLE, "no playable formats")
    track = choose_track(
        info.get("subtitles"),
        info.get("automatic_captions"),
        original_language(info),
        ctx.preferred_language,
    )
    return ProbeResult(
        metadata=meta,
        subtitle=track,
        video_stream=video,
        audio_stream=audio,
        combined_stream=combined,
        raw=info,
    )


def download_formats(probe: ProbeResult, ctx: FetchContext, *, audio_only: bool) -> Path:
    if probe.raw is None:
        raise FramescribeError(ErrorCode.FETCH_FAILED, "probe has no extraction data")
    h = ctx.max_height
    fmt = "ba/b" if audio_only else f"b[height<={h}]/bv*[height<={h}]+ba/b/bv*+ba"
    return download_info(probe.raw, ctx, fmt)


_LOGIN = (
    "log in",
    "login",
    "sign in",
    "registered users",
    "use --cookies",
    "cookies",
    "not a bot",
    "age-restricted",
    "confirm your age",
)
_UNAVAILABLE = (
    "private",
    "unavailable",
    "removed",
    "deleted",
    "does not exist",
    "not exist",
    "no longer",
    "404",
    "not found",
    "there is no video",
    "no video formats",
)
_RATE = ("rate-limit", "rate limit", "too many requests", "429", "try again later")


def classify_error(exc: DownloadError, ctx: FetchContext) -> FramescribeError:
    """Map yt-dlp errors to the tool's error codes without leaking URLs."""
    original = exc.exc_info[1] if exc.exc_info else None
    chain = [original, getattr(original, "cause", None)]
    for item in chain:
        if isinstance(item, ProxyError):
            return FramescribeError(ErrorCode.EGRESS_UNAVAILABLE, "egress proxy not reachable")
        if isinstance(item, HTTPError):
            if item.status == 429:
                return FramescribeError(ErrorCode.RATE_LIMITED, "platform rate limit")
            if item.status in (404, 410):
                return FramescribeError(ErrorCode.UNAVAILABLE, f"HTTP {item.status}")
        if isinstance(item, TransportError) and ctx.proxy and _looks_like_connect_failure(item):
            return FramescribeError(ErrorCode.EGRESS_UNAVAILABLE, "egress proxy not reachable")
    if isinstance(original, GeoRestrictedError):
        return FramescribeError(ErrorCode.UNAVAILABLE, "geo-restricted")
    msg = str(exc).lower()
    if "unsupported url" in msg or "no suitable extractor" in msg:
        return FramescribeError(ErrorCode.UNSUPPORTED_PLATFORM, "URL not supported")
    if any(k in msg for k in _RATE):
        return FramescribeError(ErrorCode.RATE_LIMITED, "platform rate limit")
    if any(k in msg for k in _LOGIN):
        return FramescribeError(ErrorCode.LOGIN_REQUIRED, "platform requires a login session")
    if any(k in msg for k in _UNAVAILABLE):
        return FramescribeError(ErrorCode.UNAVAILABLE, "media is private, removed or blocked")
    if "file is larger than max-filesize" in msg:
        return FramescribeError(ErrorCode.TOO_LONG, "file exceeds size limit")
    if ctx.proxy and ("proxy" in msg or "connection refused" in msg or "tunnel" in msg):
        return FramescribeError(ErrorCode.EGRESS_UNAVAILABLE, "egress proxy not reachable")
    return FramescribeError(ErrorCode.FETCH_FAILED, "platform fetch failed")


def _looks_like_connect_failure(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(
        k in text
        for k in (
            "connection refused",
            "proxy",
            "tunnel",
            "name or service",
            "failed to establish",
            "timed out",
        )
    )
