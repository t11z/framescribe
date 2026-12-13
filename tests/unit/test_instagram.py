import pytest

from framescribe.common.errors import ErrorCode, FramescribeError
from framescribe.common.models import MediaKind
from framescribe.worker.fetch import instagram, ytdlp
from framescribe.worker.fetch.base import FetchContext, ImageItem

URL = "https://www.instagram.com/p/ABC123/"


@pytest.fixture
def ctx(tmp_path):
    return FetchContext(workdir=tmp_path, proxy=None)


def test_single_image_post_from_thumbnails(monkeypatch, ctx):
    seen = {}

    def fake_extract(url, ctx, **extra):
        seen.update(extra)
        return {
            "id": "ABC123",
            "uploader": "someone",
            "description": "caption",
            "formats": [],
            "thumbnails": [
                {"url": "https://cdn/small.jpg", "width": 320, "height": 320},
                {"url": "https://cdn/big.jpg", "width": 1080, "height": 1080},
            ],
        }

    monkeypatch.setattr(ytdlp, "extract", fake_extract)
    probe = instagram.InstagramAdapter().probe(URL, ctx)
    assert seen == {"ignore_no_formats_error": True}
    assert probe.metadata.kind is MediaKind.IMAGE
    assert [type(i) for i in probe.items] == [ImageItem]
    assert probe.items[0].url == "https://cdn/big.jpg"


def test_video_post_without_formats_is_not_an_image(monkeypatch, ctx):
    monkeypatch.setattr(
        ytdlp, "extract", lambda url, ctx, **kw: {"id": "x", "duration": 12, "thumbnail": "t"}
    )
    with pytest.raises(FramescribeError) as exc:
        instagram.InstagramAdapter().probe(URL, ctx)
    assert exc.value.code is ErrorCode.UNAVAILABLE


def test_reel_does_not_suppress_format_errors(monkeypatch, ctx):
    seen = {}

    def fake_extract(url, ctx, **extra):
        seen.update(extra)
        raise FramescribeError(ErrorCode.LOGIN_REQUIRED, "login")

    monkeypatch.setattr(ytdlp, "extract", fake_extract)
    with pytest.raises(FramescribeError):
        instagram.InstagramAdapter().probe("https://www.instagram.com/reel/XYZ/", ctx)
    assert seen == {}
