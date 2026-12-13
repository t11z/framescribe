import base64
import dataclasses
import functools
import http.server
import io
import shutil
import subprocess
import threading

import pytest
from PIL import Image

from framescribe.common.errors import ErrorCode, FramescribeError
from framescribe.common.models import MediaKind, MediaMetadata, Platform, Segment, TranscriptSource
from framescribe.common.worker_api import FetchRequest, FramesRequest
from framescribe.config import CacheSettings, EgressSettings, Limits, Settings, WorkerSettings
from framescribe.worker import jobs as jobs_mod
from framescribe.worker.cache import MediaCache
from framescribe.worker.fetch.base import FetchAdapter, ImageItem, ProbeResult, StreamRef, VideoItem
from framescribe.worker.fetch.subtitles import SubtitleTrack
from framescribe.worker.transcribe import Transcription

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg missing")


@pytest.fixture(scope="module")
def media_dir(tmp_path_factory):
    d = tmp_path_factory.mktemp("srv")
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=6:size=640x360:rate=25",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=6",
            "-shortest",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(d / "v.mp4"),
        ],
        check=True,
    )
    img = Image.new("RGB", (2000, 1000), "blue")
    img.save(d / "i.png")
    return d


@pytest.fixture(scope="module")
def server(media_dir):
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(media_dir))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


class FakeAdapter(FetchAdapter):
    platform = Platform.YOUTUBE

    def __init__(self, base, media_dir, *, subtitle=True, filesize=1000, items=False):
        self.base, self.media_dir = base, media_dir
        self.subtitle, self.filesize, self.items = subtitle, filesize, items
        self.probes = 0
        self.downloads = []

    def _video_probe(self, duration=6.0):
        stream = StreamRef(
            url=f"{self.base}/v.mp4",
            headers={},
            has_video=True,
            has_audio=True,
            filesize=self.filesize,
        )
        return ProbeResult(
            metadata=MediaMetadata(
                platform=Platform.YOUTUBE,
                source_url="u",
                platform_id="x",
                kind=MediaKind.VIDEO,
                duration=duration,
            ),
            subtitle=SubtitleTrack("en", "srt", f"{self.base}/s.srt", False)
            if self.subtitle
            else None,
            video_stream=stream,
            audio_stream=stream,
            combined_stream=stream,
        )

    def probe(self, url, ctx, hint=None):
        self.probes += 1
        if self.items:
            p = ProbeResult(
                metadata=MediaMetadata(
                    platform=Platform.YOUTUBE,
                    source_url="u",
                    platform_id="c",
                    kind=MediaKind.CAROUSEL,
                ),
                items=[ImageItem(1, f"{self.base}/i.png"), VideoItem(2, self._video_probe())],
            )
            return p
        return self._video_probe(duration=99999 if "long" in url else 6.0)

    def subtitle_text(self, track, ctx):
        return "1\n00:00:01,000 --> 00:00:02,000\nhello\n"

    def download(self, probe, ctx, *, audio_only):
        self.downloads.append(audio_only)
        target = ctx.workdir / ("a.m4a" if audio_only else "v.mp4")
        shutil.copy(self.media_dir / "v.mp4", target)
        return target


class FakeBackend:
    name = "fake"

    def __init__(self):
        self.calls = 0

    def transcribe(self, audio, language):
        self.calls += 1
        assert audio.suffix == ".wav" and audio.exists()
        return Transcription([Segment(start=0, end=1, text="local")], "de", "fake")


def make_runner(tmp_path, monkeypatch, adapter, sliding=1800):
    settings = Settings(
        egress=EgressSettings(direct=True),
        cache=CacheSettings(dir=tmp_path / "cache", sliding_seconds=sliding),
        worker=WorkerSettings(workdir=tmp_path / "work"),
    )
    monkeypatch.setattr(jobs_mod, "adapter_for", lambda platform: adapter)
    backend = FakeBackend()
    cache = MediaCache(settings.cache)
    return jobs_mod.JobRunner(settings, cache, [backend]), cache, backend


def req(**kw):
    base = dict(
        media_id="m1", url="https://www.youtube.com/watch?v=aaaaaaaaaaa", platform="youtube"
    )
    base.update(kw)
    return base


def test_fetch_with_subtitles_caches_short_file(tmp_path, monkeypatch, server, media_dir):
    adapter = FakeAdapter(server, media_dir)
    runner, cache, backend = make_runner(tmp_path, monkeypatch, adapter)
    res = runner.fetch(FetchRequest(**req()))
    assert res.video.transcript_source is TranscriptSource.PLATFORM
    assert [s.text for s in res.video.segments] == ["hello"]
    assert res.video.cached and backend.calls == 0
    assert adapter.downloads == [False]
    assert cache.get("m1").file.exists()
    assert not any((tmp_path / "work").iterdir())  # job dir cleaned


def test_fetch_without_subtitles_transcribes_from_cached_file(
    tmp_path, monkeypatch, server, media_dir
):
    adapter = FakeAdapter(server, media_dir, subtitle=False)
    runner, cache, backend = make_runner(tmp_path, monkeypatch, adapter)
    res = runner.fetch(FetchRequest(**req()))
    assert res.video.transcript_source is TranscriptSource.LOCAL
    assert res.video.language == "de" and backend.calls == 1
    assert adapter.downloads == [False]  # no separate audio download
    assert cache.get("m1").file.exists()


def test_long_media_keeps_stream_and_downloads_audio_only(tmp_path, monkeypatch, server, media_dir):
    adapter = FakeAdapter(server, media_dir, subtitle=False, filesize=500 * 1024 * 1024)
    runner, cache, _ = make_runner(tmp_path, monkeypatch, adapter)
    res = runner.fetch(FetchRequest(**req()))
    assert adapter.downloads == [True]
    entry = cache.get("m1")
    assert entry.file is None and entry.stream is not None
    assert not res.video.cached


def test_too_long(tmp_path, monkeypatch, server, media_dir):
    adapter = FakeAdapter(server, media_dir)
    runner, _, _ = make_runner(tmp_path, monkeypatch, adapter)
    with pytest.raises(FramescribeError) as exc:
        runner.fetch(FetchRequest(**req(url="https://www.youtube.com/watch?v=long")))
    assert exc.value.code is ErrorCode.TOO_LONG


def test_carousel(tmp_path, monkeypatch, server, media_dir):
    adapter = FakeAdapter(server, media_dir, items=True)
    runner, cache, _ = make_runner(tmp_path, monkeypatch, adapter)
    res = runner.fetch(FetchRequest(**req(limits=Limits(frame_max_edge=500))))
    assert res.metadata.image_count == 2
    with Image.open(io.BytesIO(base64.b64decode(res.images[0].jpeg_b64))) as img:
        assert img.size == (500, 250)
    assert res.children[0].media_id == "m1-2" and res.children[0].index == 2
    assert cache.get("m1-2") is not None


def test_frames_from_cache_without_probe(tmp_path, monkeypatch, server, media_dir):
    adapter = FakeAdapter(server, media_dir)
    runner, _, _ = make_runner(tmp_path, monkeypatch, adapter)
    runner.fetch(FetchRequest(**req()))
    probes = adapter.probes
    res = runner.frames(FramesRequest(**req(timestamps=[1.0, 3.5, 60.0])))
    assert adapter.probes == probes
    assert res.frames[0].jpeg_b64 and res.frames[1].jpeg_b64
    assert res.frames[2].error == "invalid_request"


def test_frames_cache_disabled_uses_remote_stream(tmp_path, monkeypatch, server, media_dir):
    adapter = FakeAdapter(server, media_dir)
    runner, cache, _ = make_runner(tmp_path, monkeypatch, adapter, sliding=0)
    res = runner.frames(FramesRequest(**req(timestamps=[2.0])))
    assert adapter.probes == 1 and res.frames[0].jpeg_b64
    assert cache.get("m1") is None


def test_frames_limit(tmp_path, monkeypatch, server, media_dir):
    runner, _, _ = make_runner(tmp_path, monkeypatch, FakeAdapter(server, media_dir))
    with pytest.raises(FramescribeError):
        runner.frames(FramesRequest(**req(timestamps=list(range(20)))))


def test_no_egress_fails_closed(tmp_path, monkeypatch, server, media_dir):
    runner, _, _ = make_runner(tmp_path, monkeypatch, FakeAdapter(server, media_dir))
    runner.settings.egress = EgressSettings()
    with pytest.raises(FramescribeError) as exc:
        runner.fetch(FetchRequest(**req()))
    assert exc.value.code is ErrorCode.EGRESS_UNAVAILABLE


class RejectingStreamAdapter(FakeAdapter):
    """Stream URL is refused for direct reads (as some YouTube streams are)."""

    def _video_probe(self, duration=6.0):
        p = super()._video_probe(duration)
        p.video_stream = dataclasses.replace(p.video_stream, url=f"{self.base}/gone.mp4")
        return p


def test_frames_fall_back_to_download_when_stream_rejected(
    tmp_path, monkeypatch, server, media_dir
):
    adapter = RejectingStreamAdapter(server, media_dir)
    runner, cache, _ = make_runner(tmp_path, monkeypatch, adapter)
    res = runner.frames(FramesRequest(**req(timestamps=[1.0, 2.0])))
    assert all(f.jpeg_b64 for f in res.frames)
    assert adapter.downloads == [False]
    assert cache.get("m1").file is not None
    # Next call is served from the cached file.
    res = runner.frames(FramesRequest(**req(timestamps=[3.0])))
    assert res.frames[0].jpeg_b64 and adapter.downloads == [False]
