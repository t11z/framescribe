"""Local media operations with ffmpeg and Pillow: frames, audio, image scaling.

Remote sources are read through the job's egress proxy; ffmpeg gets it explicitly via
``-http_proxy`` so nothing depends on environment variables.
"""

from __future__ import annotations

import io
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path

from ..common.errors import ErrorCode, FramescribeError
from .fetch.base import StreamRef

FFMPEG = "ffmpeg"
FFPROBE = "ffprobe"
JPEG_QUALITY = 85


class _NoOutput(Exception):
    """ffmpeg ran fine but produced nothing (newer versions exit non-zero for that)."""


def _run(args: list[str], timeout: float) -> bytes:
    try:
        proc = subprocess.run(args, capture_output=True, timeout=timeout, check=False)
    except FileNotFoundError as exc:
        raise FramescribeError(ErrorCode.FETCH_FAILED, f"{args[0]} is not installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise FramescribeError(ErrorCode.FETCH_FAILED, "ffmpeg timed out") from exc
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", "replace").lower()
        if "nothing was written" in stderr or "output file is empty" in stderr:
            raise _NoOutput
        if "proxy" in stderr or "connection refused" in stderr:
            raise FramescribeError(ErrorCode.EGRESS_UNAVAILABLE, "egress proxy not reachable")
        if "403" in stderr or "404" in stderr or "410" in stderr:
            # Expired or IP-bound stream URL; the caller re-resolves.
            raise FramescribeError(ErrorCode.UNAVAILABLE, "stream URL rejected")
        raise FramescribeError(ErrorCode.FETCH_FAILED, "ffmpeg failed")
    return proc.stdout


def _scale_filter(max_edge: int) -> str:
    # Fit into a max_edge box, never upscale, keep even dimensions for encoders.
    return f"scale='if(gt(iw,ih),min({max_edge},iw),-2)':'if(gt(iw,ih),-2,min({max_edge},ih))'"


def _input_args(source: Path | StreamRef, proxy: str | None, seek: float | None) -> list[str]:
    """Input options; ``-ss`` before ``-i`` makes ffmpeg seek (range requests on HTTP)."""
    args: list[str] = []
    if isinstance(source, StreamRef):
        if proxy:
            args += ["-http_proxy", proxy]
        if source.headers:
            args += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in source.headers.items())]
        args += ["-rw_timeout", "30000000"]
    if seek is not None:
        args += ["-ss", f"{seek:.3f}"]
    args += ["-i", str(source) if isinstance(source, Path) else source.url]
    return args


MAX_AVAILABILITY_WAIT = 20.0


def wait_until_available(source: StreamRef, clock=time.time, sleep=time.sleep) -> None:
    """Some stream URLs are served only a few seconds after extraction (YouTube's TV
    client sets ``available_at``); reading earlier gets HTTP 403."""
    if source.available_at is None:
        return
    delay = source.available_at - clock()
    if delay > 0:
        sleep(min(delay + 0.5, MAX_AVAILABILITY_WAIT))


def grab_frame(
    source: Path | StreamRef,
    timestamp: float,
    *,
    max_edge: int,
    proxy: str | None = None,
    timeout: float = 60.0,
) -> bytes:
    """Return one JPEG frame at ``timestamp`` seconds.

    For remote streams ffmpeg seeks with HTTP range requests, so only the bytes around
    the timestamp travel through the home uplink.
    """
    ts = max(0.0, float(timestamp))
    if isinstance(source, StreamRef):
        wait_until_available(source)
    args = [FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error"]
    args += _input_args(source, proxy, ts)
    args += [
        "-frames:v",
        "1",
        "-vf",
        _scale_filter(max_edge),
        "-q:v",
        "3",
        "-f",
        "image2pipe",
        "-c:v",
        "mjpeg",
        "pipe:1",
    ]
    try:
        data = _run(args, timeout)
    except _NoOutput:
        data = b""
    if not data:
        raise FramescribeError(ErrorCode.INVALID_REQUEST, f"no frame at {ts:.1f}s")
    return data


def grab_frames(
    source: Path | StreamRef,
    timestamps: Sequence[float],
    *,
    max_edge: int,
    proxy: str | None = None,
) -> list[bytes]:
    return [grab_frame(source, t, max_edge=max_edge, proxy=proxy) for t in timestamps]


def extract_audio(source: Path, dest: Path, timeout: float = 600.0) -> Path:
    """Convert to 16 kHz mono WAV, the input format of the transcription backends."""
    _run_checked(
        [
            FFMPEG,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(source),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(dest),
        ],
        timeout,
    )
    return dest


def decode_pcm(source: Path, timeout: float = 600.0) -> bytes:
    """Decode to raw 16 kHz mono float32 samples (little endian), as Whisper expects them.

    Decoding here instead of in faster-whisper keeps the transcription independent of
    the PyAV API, which faster-whisper calls with arguments newer PyAV releases reject.
    """
    return _run_checked(
        [
            FFMPEG,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(source),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "f32le",
            "-",
        ],
        timeout,
    )


def _run_checked(args: list[str], timeout: float) -> bytes:
    try:
        return _run(args, timeout)
    except _NoOutput as exc:
        raise FramescribeError(ErrorCode.FETCH_FAILED, "ffmpeg produced no output") from exc


def media_duration(source: Path, timeout: float = 30.0) -> float | None:
    try:
        proc = subprocess.run(
            [
                FFPROBE,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nw=1:nk=1",
                str(source),
            ],
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        return float(proc.stdout.decode().strip())
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return None


def scale_image(data: bytes, max_edge: int) -> bytes:
    """Re-encode an image as JPEG that fits into ``max_edge``. Also strips metadata."""
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            img.thumbnail((max_edge, max_edge))
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=JPEG_QUALITY, optimize=True)
            return out.getvalue()
    except (UnidentifiedImageError, OSError) as exc:
        raise FramescribeError(ErrorCode.FETCH_FAILED, "image could not be decoded") from exc
