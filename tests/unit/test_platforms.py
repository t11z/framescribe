import pytest

from framescribe.common.errors import ErrorCode, FramescribeError
from framescribe.common.models import Platform
from framescribe.common.platforms import classify_url

YT = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


@pytest.mark.parametrize(
    "raw",
    [
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42s",
        "https://youtu.be/dQw4w9WgXcQ?si=abc",
        "youtube.com/shorts/dQw4w9WgXcQ",
        "https://m.youtube.com/watch?feature=share&v=dQw4w9WgXcQ",
        "https://www.youtube.com/live/dQw4w9WgXcQ",
    ],
)
def test_youtube_normalised(raw):
    r = classify_url(raw)
    assert r.platform is Platform.YOUTUBE
    assert r.url == YT


@pytest.mark.parametrize(
    "raw,expected",
    [
        (
            "https://www.instagram.com/reel/C1a2B3c4D5e/?igsh=xyz",
            "https://www.instagram.com/reel/C1a2B3c4D5e/",
        ),
        ("https://instagram.com/reels/C1a2B3c4D5e", "https://www.instagram.com/reel/C1a2B3c4D5e/"),
        (
            "https://www.instagram.com/someuser/p/C1a2B3c4D5e/",
            "https://www.instagram.com/p/C1a2B3c4D5e/",
        ),
        ("https://instagr.am/p/C1a2B3c4D5e/", "https://www.instagram.com/p/C1a2B3c4D5e/"),
    ],
)
def test_instagram(raw, expected):
    r = classify_url(raw)
    assert r.platform is Platform.INSTAGRAM
    assert r.url == expected


def test_tiktok_variants():
    v = classify_url("https://www.tiktok.com/@user.name/video/7300000000000000000?lang=de")
    assert (v.platform, v.hint, v.short_link) == (Platform.TIKTOK, None, False)
    assert "?" not in v.url
    p = classify_url("https://www.tiktok.com/@user/photo/7300000000000000001")
    assert p.hint == "photo"
    s = classify_url("https://vm.tiktok.com/ZMabcdef/")
    assert s.short_link


@pytest.mark.parametrize(
    "raw",
    [
        "https://evil.example/watch?v=dQw4w9WgXcQ",
        "https://youtube.com.evil.example/watch?v=dQw4w9WgXcQ",
        "https://user:pw@www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://www.youtube.com:8443/watch?v=dQw4w9WgXcQ",
        "https://www.youtube.com/playlist?list=PL123",
        "https://www.instagram.com/someuser/",
        "https://www.tiktok.com/@someuser",
        "file:///etc/passwd",
        "http://127.0.0.1/",
    ],
)
def test_rejected(raw):
    with pytest.raises(FramescribeError) as exc:
        classify_url(raw)
    assert exc.value.code is ErrorCode.UNSUPPORTED_PLATFORM
