"""TikTok: videos via yt-dlp, photo posts via gallery-dl (yt-dlp does not support them)."""

from __future__ import annotations

from pathlib import Path

import httpx

from ...common.errors import ErrorCode, FramescribeError
from ...common.models import MediaKind, MediaMetadata, Platform
from ...common.platforms import classify_url
from . import gallery, ytdlp
from .base import FetchAdapter, FetchContext, ImageItem, ProbeResult, VideoItem
from .http import client

_REFERER = {"Referer": "https://www.tiktok.com/"}


class TikTokAdapter(FetchAdapter):
    platform = Platform.TIKTOK

    def probe(self, url: str, ctx: FetchContext, hint: str | None = None) -> ProbeResult:
        if hint == "short" or classify_url(url).short_link:
            resolved = classify_url(resolve_short_link(url, ctx))
            if resolved.platform is not Platform.TIKTOK or resolved.short_link:
                raise FramescribeError(ErrorCode.UNSUPPORTED_PLATFORM, "short link left TikTok")
            url, hint = resolved.url, resolved.hint
        if hint == "photo":
            return self._probe_photo(url, ctx)
        try:
            info = ytdlp.extract(url, ctx)
        except FramescribeError as exc:
            # A photo post addressed through a /video/ URL has no video formats.
            if exc.code is ErrorCode.UNAVAILABLE:
                try:
                    return self._probe_photo(url, ctx)
                except FramescribeError:
                    raise exc from None
            raise
        return ytdlp.video_probe(info, self, url, ctx)

    def _probe_photo(self, url: str, ctx: FetchContext) -> ProbeResult:
        post = gallery.extract(url, ctx, "tiktok")
        info = post.post
        images = post.images
        if not images:
            raise FramescribeError(ErrorCode.UNAVAILABLE, "post has no images")
        meta = MediaMetadata(
            platform=self.platform,
            source_url=url,
            platform_id=str(info.get("id") or ""),
            kind=MediaKind.IMAGE if len(images) == 1 else MediaKind.CAROUSEL,
            author=info.get("user") or None,
            published=gallery.published(info),
            description=info.get("desc") or None,
            image_count=len(images),
        )
        items: list[ImageItem | VideoItem] = [
            ImageItem(index=int(kw.get("num") or i), url=u, headers=dict(_REFERER))
            for i, (u, kw) in enumerate(images, 1)
        ]
        return ProbeResult(metadata=meta, items=items)

    def download(self, probe: ProbeResult, ctx: FetchContext, *, audio_only: bool) -> Path:
        return ytdlp.download_formats(probe, ctx, audio_only=audio_only)


def resolve_short_link(url: str, ctx: FetchContext, max_hops: int = 5) -> str:
    """Follow redirects of vm.tiktok.com style links, but only within TikTok's hosts."""
    current = url
    with client(ctx) as c:
        c.follow_redirects = False
        for _ in range(max_hops):
            try:
                resp = c.head(current)
            except httpx.HTTPError as exc:
                if ctx.proxy and isinstance(exc, httpx.ProxyError | httpx.ConnectError):
                    raise FramescribeError(
                        ErrorCode.EGRESS_UNAVAILABLE, "egress proxy not reachable"
                    ) from exc
                raise FramescribeError(ErrorCode.FETCH_FAILED, "short link failed") from exc
            if resp.status_code not in (301, 302, 303, 307, 308):
                return current
            target = (
                str(resp.next_request.url)
                if resp.next_request
                else resp.headers.get("location", "")
            )
            try:
                classified = classify_url(target)
            except FramescribeError:
                raise FramescribeError(
                    ErrorCode.UNSUPPORTED_PLATFORM, "short link points outside TikTok"
                ) from None
            if classified.platform is not Platform.TIKTOK:
                raise FramescribeError(
                    ErrorCode.UNSUPPORTED_PLATFORM, "short link points outside TikTok"
                )
            current = target
    raise FramescribeError(ErrorCode.FETCH_FAILED, "too many redirects")
