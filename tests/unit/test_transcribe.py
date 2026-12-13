import http.server
import json
import threading

import pytest

from framescribe.common.errors import FramescribeError
from framescribe.common.models import Segment
from framescribe.config import EgressSettings, TranscriptionBackend
from framescribe.worker.transcribe import OpenAICompatible, Transcription, build_chain, transcribe


class Handler(http.server.BaseHTTPRequestHandler):
    seen = {}

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        Handler.seen = {"path": self.path, "auth": self.headers.get("Authorization"), "body": body}
        out = json.dumps(
            {
                "language": "german",
                "segments": [
                    {"start": 0.0, "end": 1.5, "text": " Hallo "},
                    {"start": 1.5, "end": 2.0, "text": " "},
                ],
            }
        )
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(out.encode())

    def log_message(self, *a):
        pass


@pytest.fixture
def api():
    httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/v1"
    httpd.shutdown()


def test_openai_compatible(api, tmp_path):
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"RIFF....")
    cfg = TranscriptionBackend(kind="openai", base_url=api, api_key="k", via_egress=False)
    res = OpenAICompatible(cfg, EgressSettings(direct=True)).transcribe(wav, "de")
    assert [s.text for s in res.segments] == ["Hallo"]
    assert Handler.seen["path"] == "/v1/audio/transcriptions"
    assert Handler.seen["auth"] == "Bearer k"
    assert b'name="language"' in Handler.seen["body"] and b"verbose_json" in Handler.seen["body"]


def test_chain_falls_back(tmp_path):
    class Broken:
        name = "broken"

        def transcribe(self, audio, language):
            raise RuntimeError("down")

    class Ok:
        name = "ok"

        def transcribe(self, audio, language):
            return Transcription([Segment(start=0, end=1, text="x")], "en", "ok")

    assert transcribe([Broken(), Ok()], tmp_path / "a.wav").backend == "ok"
    with pytest.raises(FramescribeError):
        transcribe([Broken()], tmp_path / "a.wav")


def test_build_chain_order():
    chain = build_chain(
        [
            TranscriptionBackend(kind="openai", base_url="http://gpu:8000/v1"),
            TranscriptionBackend(),
        ],
        EgressSettings(proxy="http://egress:3128"),
    )
    assert [b.name for b in chain] == ["http://gpu:8000/v1", "local"]
    assert chain[0].proxy == "http://egress:3128"


def test_local_whisper_passes_decoded_samples(monkeypatch, tmp_path):
    """faster-whisper gets a float32 array, never a path (its PyAV decoding breaks)."""
    import numpy as np

    from framescribe.worker import transcribe as tr

    seen = {}

    class Seg:
        start, end, text = 0.0, 1.234, " Hallo "

    class Info:
        language = "de"

    class Model:
        def transcribe(self, audio, **kw):
            seen["audio"] = audio
            return iter([Seg()]), Info()

    monkeypatch.setattr(tr, "decode_pcm", lambda p: np.zeros(1600, dtype="<f4").tobytes())
    lw = tr.LocalWhisper(TranscriptionBackend())
    monkeypatch.setattr(lw, "_model", lambda: Model())
    res = lw.transcribe(tmp_path / "a.wav", None)
    assert isinstance(seen["audio"], np.ndarray) and seen["audio"].dtype == np.float32
    assert seen["audio"].size == 1600
    assert res.language == "de" and [s.text for s in res.segments] == ["Hallo"]


def test_local_whisper_empty_audio(monkeypatch, tmp_path):
    from framescribe.worker import transcribe as tr

    monkeypatch.setattr(tr, "decode_pcm", lambda p: b"")
    lw = tr.LocalWhisper(TranscriptionBackend())
    monkeypatch.setattr(lw, "_model", lambda: pytest.fail("model must not run"))
    assert lw.transcribe(tmp_path / "a.wav", None).segments == []


def test_decode_pcm_with_ffmpeg(tmp_path):
    import shutil
    import subprocess

    import numpy as np

    from framescribe.worker.media import decode_pcm

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    src = tmp_path / "tone.m4a"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=f=440:d=1:r=44100",
            "-ac",
            "2",
            str(src),
        ],
        check=True,
    )
    samples = np.frombuffer(decode_pcm(src), dtype="<f4")
    assert 15000 < samples.size < 17500  # ~1 s at 16 kHz, encoder padding allowed
    assert 0.1 < float(np.abs(samples).max()) <= 1.0
