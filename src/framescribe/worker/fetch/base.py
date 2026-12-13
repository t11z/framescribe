"""Common types for the platform fetch adapters.

An adapter knows how to talk to one platform. It never decides policy (what to download,
how long to keep it); the worker's job runner does that. All network traffic of an adapter
goes through ``FetchContext.proxy`` so that stream resolution and download use the same exit
(spec: "Ein Ausgang pro Abruf").
"""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ...common.errors import ErrorCode, FramescribeError
from ...common.models import MediaKind, MediaMetadata, Platform
from .subtitles import SubtitleTrack


@dataclass
class FetchContext:
    """Everything an adapter needs for one job."""

    workdir: Path
    proxy: str | None  # None means direct egress (mode A); the worker enforces the choice
    cookies: str | None = None  # Netscape cookies.txt content of the platform session
    socket_timeout: float = 30.0
    max_height: int = 720  # resolution cap for video downloads and frame streams
    max_filesize: int | None = None  # bytes, for full downloads
    js_runtimes: dict[str, dict] = field(default_factory=lambda: {"deno": {}, "node": {}})
    preferred_language: str | None = None


@dataclass(frozen=True)
class StreamRef:
    """A resolved, directly fetchable media URL. Bound to the egress IP and expiring."""

    url: str
    headers: dict[str, str]
    has_video: bool
    has_audio: bool
    expires_at: float | None = None
    filesize: int | None = None
    # Some platforms hand out URLs that are served only from this time on (epoch seconds).
    available_at: float | None = None


@dataclass
class ImageItem:
    index: int  # 1-based position in the post
    url: str
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class VideoItem:
    """A video inside a carousel. It becomes its own media in the frontend."""

    index: int
    probe: ProbeResult


@dataclass
class ProbeResult:
    metadata: MediaMetadata
    subtitle: SubtitleTrack | None = None
    # Video: best stream for frame grabbing (video, capped height) and for audio.
    video_stream: StreamRef | None = None
    audio_stream: StreamRef | None = None
    # A single file that has both audio and video below the height cap, if any.
    combined_stream: StreamRef | None = None
    items: list[ImageItem | VideoItem] = field(default_factory=list)
    # Adapter-private data needed for later downloads (e.g. the yt-dlp info dict).
    raw: dict[str, Any] | None = field(default=None, repr=False)

    @property
    def images(self) -> list[ImageItem]:
        return [i for i in self.items if isinstance(i, ImageItem)]

    @property
    def videos(self) -> list[VideoItem]:
        return [i for i in self.items if isinstance(i, VideoItem)]


class FetchAdapter(abc.ABC):
    platform: Platform

    @abc.abstractmethod
    def probe(self, url: str, ctx: FetchContext, hint: str | None = None) -> ProbeResult:
        """Resolve metadata, subtitle track, streams and carousel items. No media download."""

    @abc.abstractmethod
    def download(self, probe: ProbeResult, ctx: FetchContext, *, audio_only: bool) -> Path:
        """Download the media file (audio only, or a combined file up to the height cap)."""

    def subtitle_text(self, track: SubtitleTrack, ctx: FetchContext) -> str:
        from .http import get_text

        return get_text(track.url, ctx, headers=track.headers)


def metadata_from_info(
    info: dict[str, Any], platform: Platform, source_url: str, kind: MediaKind
) -> MediaMetadata:
    published = None
    if ts := info.get("timestamp"):
        published = datetime.fromtimestamp(ts, tz=UTC)
    elif d := info.get("upload_date"):
        try:
            published = datetime.strptime(d, "%Y%m%d").replace(tzinfo=UTC)
        except ValueError:
            published = None
    author = info.get("channel") or info.get("uploader") or info.get("uploader_id")
    title = info.get("title")
    description = info.get("description")
    if title and description and title.strip() == description.strip()[: len(title.strip())]:
        # Instagram and TikTok often use the caption's start as title.
        title = None
    return MediaMetadata(
        platform=platform,
        source_url=source_url,
        platform_id=str(info.get("id") or ""),
        kind=kind,
        title=title,
        author=author,
        duration=float(info["duration"]) if info.get("duration") else None,
        published=published,
        description=description,
    )


def require(condition: bool, code: ErrorCode, message: str) -> None:
    if not condition:
        raise FramescribeError(code, message)
