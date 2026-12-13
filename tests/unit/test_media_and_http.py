import io
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from framescribe.common.errors import ErrorCode, FramescribeError
from framescribe.worker import media
from framescribe.worker.fetch.base import FetchContext
from framescribe.worker.fetch.gallery import _cookies_dict
from framescribe.worker.fetch.http import get_bytes

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg missing")


@pytest.fixture(scope="module")
def sample_video(tmp_path_factory):
    path = tmp_path_factory.mktemp("media") / "sample.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=5:size=1280x720:rate=25",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=5",
            "-shortest",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(path),
        ],
        check=True,
    )
    return path


@needs_ffmpeg
def test_grab_frame_scaled(sample_video):
    data = media.grab_frame(sample_video, 2.5, max_edge=640)
    with Image.open(io.BytesIO(data)) as img:
        assert img.format == "JPEG"
        assert img.size == (640, 360)


@needs_ffmpeg
def test_grab_frame_beyond_end(sample_video):
    with pytest.raises(FramescribeError) as exc:
        media.grab_frame(sample_video, 60, max_edge=640)
    assert exc.value.code is ErrorCode.INVALID_REQUEST


@needs_ffmpeg
def test_extract_audio(sample_video, tmp_path):
    wav = media.extract_audio(sample_video, tmp_path / "a.wav")
    assert wav.stat().st_size > 100_000
    assert 4.5 < media.media_duration(wav) < 5.5


def test_scale_image_strips_and_fits():
    src = Image.new("RGBA", (3000, 1500), (255, 0, 0, 128))
    buf = io.BytesIO()
    src.save(buf, format="PNG")
    out = media.scale_image(buf.getvalue(), 1024)
    with Image.open(io.BytesIO(out)) as img:
        assert img.format == "JPEG" and img.size == (1024, 512)


def test_scale_image_garbage():
    with pytest.raises(FramescribeError):
        media.scale_image(b"not an image", 100)


def test_http_dead_proxy_is_egress_unavailable(tmp_path):
    ctx = FetchContext(workdir=tmp_path, proxy="http://127.0.0.1:9", socket_timeout=2)
    with pytest.raises(FramescribeError) as exc:
        get_bytes("https://www.youtube.com/", ctx)
    assert exc.value.code is ErrorCode.EGRESS_UNAVAILABLE


def test_cookie_conversion():
    text = (
        "# Netscape HTTP Cookie File\n"
        ".tiktok.com\tTRUE\t/\tTRUE\t2000000000\tsessionid\tabc\n"
        "#HttpOnly_.tiktok.com\tTRUE\t/\tTRUE\t2000000000\ttt_csrf\txyz\n"
    )
    assert _cookies_dict(text) == {"sessionid": "abc", "tt_csrf": "xyz"}


def test_grab_frame_nothing_written_is_invalid_request(monkeypatch):
    # ffmpeg 7+ exits non-zero when a seek lands behind the end.
    def fake_run(*a, **kw):
        return subprocess.CompletedProcess(
            a, 234, b"", b"Output file is empty, nothing was written"
        )

    monkeypatch.setattr(media.subprocess, "run", fake_run)
    with pytest.raises(FramescribeError) as exc:
        media.grab_frame(Path("x.mp4"), 99, max_edge=640)
    assert exc.value.code is ErrorCode.INVALID_REQUEST


def test_missing_binaries_do_not_crash(monkeypatch, tmp_path):
    def missing(*a, **kw):
        raise FileNotFoundError("ffmpeg")

    monkeypatch.setattr(media.subprocess, "run", missing)
    assert media.media_duration(tmp_path / "a.wav") is None
    with pytest.raises(FramescribeError) as exc:
        media.extract_audio(tmp_path / "a.mp4", tmp_path / "a.wav")
    assert exc.value.code is ErrorCode.FETCH_FAILED


def test_wait_until_available():
    from framescribe.worker.fetch.base import StreamRef

    slept = []
    ref = StreamRef("u", {}, True, False, available_at=106.0)
    media.wait_until_available(ref, clock=lambda: 100.0, sleep=slept.append)
    media.wait_until_available(ref, clock=lambda: 200.0, sleep=slept.append)
    far = StreamRef("u", {}, True, False, available_at=1000.0)
    media.wait_until_available(far, clock=lambda: 100.0, sleep=slept.append)
    assert slept == [6.5, media.MAX_AVAILABILITY_WAIT]
