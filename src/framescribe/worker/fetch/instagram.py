"""Instagram: reels and video posts via yt-dlp, image posts and carousels via both tools.

yt-dlp returns carousels as playlists; video entries carry formats, image entries carry
only thumbnails. Single-image posts make yt-dlp fail ("There is no video in this post"),
those go to gallery-dl.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...common.errors import ErrorCode, FramescribeError
from ...common.models import MediaKind, MediaMetadata, Platform
from . import gallery, ytdlp
from .base import FetchAdapter, FetchContext, ImageItem, ProbeResult, VideoItem, metadata_from_info

_REFERER = {"Referer": "https://www.instagram.com/"}


class InstagramAdapter(FetchAdapter):
    platform = Platform.INSTAGRAM

    def probe(self, url: str, ctx: FetchContext, hint: str | None = None) -> ProbeResult:
        try:
            info = ytdlp.extract(url, ctx)
        except FramescribeError as exc:
            if exc.code is ErrorCode.UNAVAILABLE and "/p/" in url:
                return self._probe_gallery(url, ctx)
            raise
        if info.get("_type") == "playlist" or info.get("entries"):
            return self._probe_carousel(info, url, ctx)
        return ytdlp.video_probe(info, self, url, ctx)

    def _probe_carousel(self, info: dict[str, Any], url: str, ctx: FetchContext) -> ProbeResult:
        entries = [e for e in (info.get("entries") or []) if e]
        first = entries[0] if entries else {}
        merged = {**first, **{k: v for k, v in info.items() if v and k != "entries"}}
        meta = metadata_from_info(merged, self.platform, url, MediaKind.CAROUSEL)
        items: list[ImageItem | VideoItem] = []
        for index, entry in enumerate(entries, 1):
            if entry.get("formats"):
                child = ytdlp.video_probe(entry, self, f"{url}?img_index={index}", ctx)
                items.append(VideoItem(index=index, probe=child))
            elif image := _best_thumbnail(entry):
                items.append(ImageItem(index=index, url=image, headers=dict(_REFERER)))
        if not items:
            raise FramescribeError(ErrorCode.UNAVAILABLE, "post has no media")
        meta.image_count = len(items)
        return ProbeResult(metadata=meta, items=items, raw=info)

    def _probe_gallery(self, url: str, ctx: FetchContext) -> ProbeResult:
        post = gallery.extract(url, ctx, "instagram")
        info = post.post
        images = post.images
        if not images:
            raise FramescribeError(ErrorCode.UNAVAILABLE, "post has no images")
        meta = MediaMetadata(
            platform=self.platform,
            source_url=url,
            platform_id=str(info.get("post_shortcode") or info.get("post_id") or ""),
            kind=MediaKind.IMAGE if len(images) == 1 else MediaKind.CAROUSEL,
            author=info.get("username") or info.get("fullname"),
            published=gallery.published(info),
            description=info.get("description") or None,
            image_count=len(images),
        )
        items: list[ImageItem | VideoItem] = [
            ImageItem(index=int(kw.get("num") or i), url=u, headers=dict(_REFERER))
            for i, (u, kw) in enumerate(images, 1)
        ]
        return ProbeResult(metadata=meta, items=items)

    def download(self, probe: ProbeResult, ctx: FetchContext, *, audio_only: bool) -> Path:
        return ytdlp.download_formats(probe, ctx, audio_only=audio_only)


def _best_thumbnail(entry: dict[str, Any]) -> str | None:
    thumbs = [t for t in (entry.get("thumbnails") or []) if t.get("url")]
    if not thumbs:
        return entry.get("thumbnail")
    best = max(
        thumbs,
        key=lambda t: (t.get("width") or 0) * (t.get("height") or 0) or t.get("preference") or 0,
    )
    return best["url"]
