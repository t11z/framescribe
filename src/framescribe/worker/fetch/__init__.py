"""Platform fetch adapters (first milestone of the architecture)."""

from __future__ import annotations

from ...common.models import Platform
from .base import FetchAdapter, FetchContext, ImageItem, ProbeResult, StreamRef, VideoItem


def adapter_for(platform: Platform) -> FetchAdapter:
    from .instagram import InstagramAdapter
    from .tiktok import TikTokAdapter
    from .youtube import YouTubeAdapter

    return {
        Platform.YOUTUBE: YouTubeAdapter,
        Platform.INSTAGRAM: InstagramAdapter,
        Platform.TIKTOK: TikTokAdapter,
    }[platform]()


__all__ = [
    "FetchAdapter",
    "FetchContext",
    "ImageItem",
    "ProbeResult",
    "StreamRef",
    "VideoItem",
    "adapter_for",
]
