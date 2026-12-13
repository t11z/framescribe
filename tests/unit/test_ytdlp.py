import pytest
from yt_dlp.networking.exceptions import HTTPError, ProxyError
from yt_dlp.utils import DownloadError, ExtractorError

from framescribe.common.errors import ErrorCode
from framescribe.worker.fetch import ytdlp
from framescribe.worker.fetch.base import FetchContext

INFO = {
    "id": "abc",
    "http_headers": {"User-Agent": "x"},
    "formats": [
        {"format_id": "sb0", "ext": "mhtml", "url": "https://sb", "format_note": "storyboard"},
        {
            "format_id": "140",
            "url": "https://a/140?expire=2000000000",
            "acodec": "mp4a",
            "vcodec": "none",
            "abr": 128,
            "protocol": "https",
        },
        {
            "format_id": "251",
            "url": "https://a/251",
            "acodec": "opus",
            "vcodec": "none",
            "abr": 140,
            "protocol": "https",
        },
        {
            "format_id": "18",
            "url": "https://a/18",
            "acodec": "mp4a",
            "vcodec": "avc1",
            "height": 360,
            "protocol": "https",
        },
        {
            "format_id": "136",
            "url": "https://a/136",
            "acodec": "none",
            "vcodec": "avc1",
            "height": 720,
            "protocol": "https",
        },
        {
            "format_id": "137",
            "url": "https://a/137",
            "acodec": "none",
            "vcodec": "avc1",
            "height": 1080,
            "protocol": "https",
        },
        {
            "format_id": "hls-720",
            "url": "https://a/hls.m3u8",
            "acodec": "mp4a",
            "vcodec": "avc1",
            "height": 720,
            "protocol": "m3u8_native",
        },
    ],
}


def test_select_streams_youtube_like():
    video, audio, combined = ytdlp.select_streams(INFO, 720)
    assert video.url == "https://a/136"
    assert audio.url == "https://a/251" and not audio.has_video
    assert combined.url == "https://a/18" and combined.has_audio and combined.has_video


def test_select_streams_only_combined_unknown_codecs():
    info = {
        "formats": [
            {"url": "https://t/1", "height": 1024, "width": 576, "protocol": "https"},
            {"url": "https://t/2", "height": 540, "width": 304, "protocol": "https"},
        ]
    }
    video, audio, combined = ytdlp.select_streams(info, 720)
    # Portrait 576x1024 is a 576p video: the cap applies to the short edge.
    assert video.url == combined.url == audio.url == "https://t/1"


def test_select_streams_avoids_watermarked_and_unknown_resolution():
    info = {
        "formats": [
            {
                "format_id": "download",
                "format_note": "watermarked",
                "url": "https://t/wm",
                "vcodec": "h264",
                "acodec": "aac",
                "protocol": "https",
            },
            {
                "format_id": "bytevc1_720p",
                "url": "https://t/720",
                "width": 720,
                "height": 1280,
                "vcodec": "h265",
                "acodec": "aac",
                "protocol": "https",
            },
            {
                "format_id": "h264_1080p",
                "url": "https://t/1080",
                "width": 1080,
                "height": 1920,
                "vcodec": "h264",
                "acodec": "aac",
                "protocol": "https",
            },
        ]
    }
    video, _, combined = ytdlp.select_streams(info, 720)
    assert video.url == combined.url == "https://t/720"


def test_stream_ref_available_at():
    info = {
        "formats": [
            {
                "url": "https://g/v",
                "height": 360,
                "vcodec": "avc1",
                "acodec": "none",
                "available_at": 1700000006,
            }
        ]
    }
    video, _, _ = ytdlp.select_streams(info, 720)
    assert video.available_at == 1700000006.0


def test_original_language_from_audio_tracks():
    info = {
        "formats": [
            {
                "url": "a",
                "acodec": "opus",
                "vcodec": "none",
                "language": "de",
                "language_preference": -1,
                "format_note": "German",
            },
            {
                "url": "b",
                "acodec": "opus",
                "vcodec": "none",
                "language": "en",
                "language_preference": 10,
                "format_note": "English original (default)",
            },
        ],
        "automatic_captions": {"en-orig": [], "de-orig": []},
    }
    assert ytdlp.original_language(info) == "en"
    assert ytdlp.original_language({"language": "en-US"}) == "en-US"
    assert ytdlp.original_language({"automatic_captions": {"fr-orig": [], "de": []}}) == "fr"
    assert ytdlp.original_language({"formats": []}) is None


def test_select_streams_all_above_cap_takes_smallest():
    info = {
        "formats": [
            {"url": "https://t/1080", "height": 1080, "vcodec": "h264", "acodec": "aac"},
            {"url": "https://t/1440", "height": 1440, "vcodec": "h264", "acodec": "aac"},
        ]
    }
    video, _, _ = ytdlp.select_streams(info, 720)
    assert video.url == "https://t/1080"


def test_expiry_parsed():
    video, audio, _ = ytdlp.select_streams({"formats": [INFO["formats"][1]]}, 720)
    assert audio.expires_at == 2000000000.0


def _err(exc):
    return DownloadError("ERROR: " + str(exc), (type(exc), exc, None))


CTX = FetchContext(workdir=None, proxy="http://egress:3128")


@pytest.mark.parametrize(
    "exc,code",
    [
        (
            ExtractorError(
                "[youtube] abc: Private video. Sign in if you've been granted access", expected=True
            ),
            ErrorCode.LOGIN_REQUIRED,
        ),
        (
            ExtractorError(
                "[youtube] abc: Video unavailable. This video has been removed by the uploader",
                expected=True,
            ),
            ErrorCode.UNAVAILABLE,
        ),
        (
            ExtractorError(
                "[Instagram] x: You need to log in to access this content. Use --cookies",
                expected=True,
            ),
            ErrorCode.LOGIN_REQUIRED,
        ),
        (
            ExtractorError(
                "[youtube] abc: This content isn't available, try again later. Your account has been rate-limited by YouTube for up to an hour",
                expected=True,
            ),
            ErrorCode.RATE_LIMITED,
        ),
        (
            ExtractorError("[TikTok] 1: There is no video in this post", expected=True),
            ErrorCode.UNAVAILABLE,
        ),
        (ExtractorError("something odd happened"), ErrorCode.FETCH_FAILED),
    ],
)
def test_classify_messages(exc, code):
    assert ytdlp.classify_error(_err(exc), CTX).code is code


def test_classify_http_429():
    class Resp:
        status = 429
        reason = "Too Many Requests"
        headers = {}
        url = "https://x"

        def close(self):
            pass

    exc = HTTPError(Resp())
    assert ytdlp.classify_error(_err(exc), CTX).code is ErrorCode.RATE_LIMITED


def test_classify_proxy_error():
    exc = ProxyError("Unable to connect to proxy")
    assert ytdlp.classify_error(_err(exc), CTX).code is ErrorCode.EGRESS_UNAVAILABLE


def test_extract_with_dead_proxy_fails_closed(tmp_path):
    ctx = FetchContext(workdir=tmp_path, proxy="http://127.0.0.1:9", socket_timeout=3)
    with pytest.raises(Exception) as exc:
        ytdlp.extract("https://www.youtube.com/watch?v=dQw4w9WgXcQ", ctx)
    assert getattr(exc.value, "code", None) is ErrorCode.EGRESS_UNAVAILABLE


def test_cookie_header_from_serialized_cookies():
    raw = (
        "ttwid=1%7Cabc; Domain=.tiktok.com; Path=/; Secure; Expires=1900000000; "
        'tt_chain_token="xyz=="; Domain=.tiktok.com; Path=/'
    )
    assert ytdlp.cookie_header(raw) == "ttwid=1%7Cabc; tt_chain_token=xyz=="
    assert ytdlp.cookie_header(None) is None


def test_stream_ref_carries_format_cookies():
    info = {
        "formats": [
            {
                "url": "https://v16.tiktokcdn.com/x?tk=tt_chain_token",
                "vcodec": "h264",
                "acodec": "aac",
                "height": 720,
                "protocol": "https",
                "http_headers": {"User-Agent": "ua"},
                "cookies": "tt_chain_token=t1; Domain=.tiktok.com; Path=/",
            }
        ]
    }
    video, _, _ = ytdlp.select_streams(info, 720)
    assert video.headers == {"User-Agent": "ua", "Cookie": "tt_chain_token=t1"}
