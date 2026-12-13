"""Local fallback transcription with an exchangeable backend chain.

Backends: faster-whisper on the CPU (default) and any service speaking the common
OpenAI-compatible ``/audio/transcriptions`` API (a GPU box in the tailnet, a local model
server, or an external provider if the operator accepts that). The chain is tried in
configured order; a failing backend hands over to the next one.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx

from ..common.errors import ErrorCode, FramescribeError
from ..common.models import Segment
from ..config import EgressSettings, TranscriptionBackend
from .media import decode_pcm

log = logging.getLogger(__name__)


@dataclass
class Transcription:
    segments: list[Segment]
    language: str | None
    backend: str


class Backend(Protocol):
    name: str

    def transcribe(self, audio: Path, language: str | None) -> Transcription: ...


class LocalWhisper:
    """faster-whisper with int8 on the CPU. The model is loaded once and kept."""

    _models: dict[tuple[str, str, int], object] = {}  # noqa: RUF012 - process-wide cache
    _lock = threading.Lock()

    def __init__(self, cfg: TranscriptionBackend) -> None:
        self.cfg = cfg
        self.name = cfg.name

    def _model(self):  # type: ignore[no-untyped-def]
        from faster_whisper import WhisperModel

        key = (self.cfg.model, self.cfg.compute_type, self.cfg.cpu_threads)
        with self._lock:
            if key not in self._models:
                self._models[key] = WhisperModel(
                    self.cfg.model,
                    device="cpu",
                    compute_type=self.cfg.compute_type,
                    cpu_threads=self.cfg.cpu_threads,
                    download_root=str(self.cfg.model_dir),
                    # The worker has no route to model hubs; models are part of the image
                    # or of a mounted volume.
                    local_files_only=True,
                )
            return self._models[key]

    def transcribe(self, audio: Path, language: str | None) -> Transcription:
        import numpy as np

        samples = np.frombuffer(decode_pcm(audio), dtype="<f4")
        if not samples.size:
            return Transcription([], None, self.name)
        model = self._model()
        segments_iter, info = model.transcribe(  # type: ignore[attr-defined]
            samples,
            language=self.cfg.language or language,
            vad_filter=True,
            beam_size=5,
            condition_on_previous_text=False,
        )
        segments = [
            Segment(start=round(s.start, 2), end=round(s.end, 2), text=s.text.strip())
            for s in segments_iter
            if s.text.strip()
        ]
        return Transcription(segments, info.language, self.name)


class OpenAICompatible:
    def __init__(self, cfg: TranscriptionBackend, egress: EgressSettings) -> None:
        self.cfg = cfg
        self.name = cfg.name
        self.proxy = egress.proxy if cfg.via_egress else None

    def transcribe(self, audio: Path, language: str | None) -> Transcription:
        assert self.cfg.base_url
        url = self.cfg.base_url.rstrip("/") + "/audio/transcriptions"
        headers = {"Authorization": f"Bearer {self.cfg.api_key}"} if self.cfg.api_key else {}
        data: dict[str, str | list[str]] = {
            "model": self.cfg.api_model,
            "response_format": "verbose_json",
            "timestamp_granularities[]": ["segment"],
        }
        if lang := self.cfg.language or language:
            data["language"] = lang
        with (
            httpx.Client(proxy=self.proxy, timeout=self.cfg.timeout_seconds, trust_env=False) as c,
            audio.open("rb") as fh,
        ):
            resp = c.post(url, headers=headers, data=data, files={"file": (audio.name, fh)})
            resp.raise_for_status()
            body = resp.json()
        raw = body.get("segments") or []
        if raw:
            segments = [
                Segment(start=float(s["start"]), end=float(s["end"]), text=str(s["text"]).strip())
                for s in raw
                if str(s.get("text", "")).strip()
            ]
        elif text := str(body.get("text", "")).strip():
            # Servers without segment support: one segment, timestamps lost.
            segments = [Segment(start=0.0, end=float(body.get("duration") or 0.0), text=text)]
        else:
            segments = []
        return Transcription(segments, body.get("language"), self.name)


def build_chain(backends: list[TranscriptionBackend], egress: EgressSettings) -> list[Backend]:
    chain: list[Backend] = []
    for cfg in backends:
        chain.append(LocalWhisper(cfg) if cfg.kind == "local" else OpenAICompatible(cfg, egress))
    return chain


def transcribe(chain: list[Backend], audio: Path, language: str | None = None) -> Transcription:
    last: Exception | None = None
    for backend in chain:
        try:
            return backend.transcribe(audio, language)
        except Exception as exc:  # any failure hands over to the next backend
            log.warning("transcription backend %s failed: %s", backend.name, type(exc).__name__)
            last = exc
    raise FramescribeError(ErrorCode.FETCH_FAILED, "no transcription backend succeeded") from last
