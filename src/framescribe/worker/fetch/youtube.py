"""YouTube: videos and Shorts via yt-dlp. Needs a JavaScript runtime (deno) for formats."""

from __future__ import annotations

from pathlib import Path

from ...common.models import Platform
from . import ytdlp
from .base import FetchAdapter, FetchContext, ProbeResult


class YouTubeAdapter(FetchAdapter):
    platform = Platform.YOUTUBE

    def probe(self, url: str, ctx: FetchContext, hint: str | None = None) -> ProbeResult:
        info = ytdlp.extract(url, ctx)
        return ytdlp.video_probe(info, self, url, ctx)

    def download(self, probe: ProbeResult, ctx: FetchContext, *, audio_only: bool) -> Path:
        return ytdlp.download_formats(probe, ctx, audio_only=audio_only)
