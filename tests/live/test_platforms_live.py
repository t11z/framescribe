"""Live checks against the real platforms. Not part of CI.

Run on a host whose egress has a residential IP, for example:

    FRAMESCRIBE_LIVE_PROXY=http://127.0.0.1:3128 \\
    FRAMESCRIBE_LIVE_URLS="https://youtu.be/...,https://www.tiktok.com/@x/video/..." \\
    uv run pytest -m live tests/live

Cookie files for Instagram and TikTok can be given with FRAMESCRIBE_LIVE_COOKIES_<PLATFORM>.
"""

import os
from pathlib import Path

import pytest

from framescribe.common.platforms import classify_url
from framescribe.worker import media
from framescribe.worker.fetch import adapter_for
from framescribe.worker.fetch.base import FetchContext
from framescribe.worker.fetch.http import get_bytes
from framescribe.worker.fetch.subtitles import parse

URLS = [u for u in os.environ.get("FRAMESCRIBE_LIVE_URLS", "").split(",") if u]

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not URLS, reason="FRAMESCRIBE_LIVE_URLS not set"),
]


@pytest.mark.parametrize("url", URLS)
def test_probe_and_sample(url, tmp_path):
    target = classify_url(url)
    cookie_file = os.environ.get(f"FRAMESCRIBE_LIVE_COOKIES_{target.platform.value.upper()}")
    ctx = FetchContext(
        workdir=tmp_path,
        proxy=os.environ.get("FRAMESCRIBE_LIVE_PROXY") or None,
        cookies=Path(cookie_file).read_text() if cookie_file else None,
    )
    adapter = adapter_for(target.platform)
    probe = adapter.probe(target.url, ctx, "short" if target.short_link else target.hint)
    assert probe.metadata.platform_id

    if probe.items:
        image = probe.images[0]
        data = media.scale_image(get_bytes(image.url, ctx, image.headers), 512)
        assert data[:2] == b"\xff\xd8"
        return

    if probe.subtitle:
        segments = parse(adapter.subtitle_text(probe.subtitle, ctx), probe.subtitle.ext)
        assert segments
    frame = media.grab_frame(probe.video_stream, 1.0, max_edge=512, proxy=ctx.proxy)
    assert frame[:2] == b"\xff\xd8"
    audio = adapter.download(probe, ctx, audio_only=True)
    assert audio.stat().st_size > 0
