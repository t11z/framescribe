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
