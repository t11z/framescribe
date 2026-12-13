"""Job runner: turns a fetch or frames request into adapter calls, cache use and transcription.

Policy lives here, not in the adapters:
- platform subtitles first, local transcription only without them;
- short media (fits the cache entry limit) are downloaded once at capped resolution and
  kept in the cache, so frames are cut locally;
- long media keep only their resolved stream URL; frames are grabbed from it with range
  requests and only the audio track is downloaded when transcription is needed;
- audio files are deleted right after transcription.
"""

from __future__ import annotations

import base64
import logging
import shutil
import tempfile
import time
from pathlib import Path

from ..common.errors import ErrorCode, FramescribeError
from ..common.models import TranscriptSource
from ..common.worker_api import (
    FetchRequest,
    FetchResponse,
    FrameOut,
    FramesRequest,
    FramesResponse,
    ImageOut,
    JobTarget,
    VideoResult,
    child_media_id,
)
from ..config import Settings
from . import media
from .cache import MediaCache
from .fetch import adapter_for
from .fetch.base import FetchAdapter, FetchContext, ProbeResult, StreamRef
from .fetch.http import get_bytes
from .fetch.subtitles import parse
from .transcribe import Backend, transcribe

log = logging.getLogger(__name__)

# Without a known file size, media up to this duration count as short.
SHORT_FALLBACK_SECONDS = 240


class JobRunner:
    def __init__(self, settings: Settings, cache: MediaCache, chain: list[Backend]) -> None:
        self.settings = settings
        self.cache = cache
        self.chain = chain
        settings.worker.workdir.mkdir(parents=True, exist_ok=True)

    # -- helpers --

    def _context(self, req: JobTarget, workdir: Path) -> FetchContext:
        egress = self.settings.egress
        if not egress.configured:
            # Fail closed: no silent direct egress.
            raise FramescribeError(ErrorCode.EGRESS_UNAVAILABLE, "no egress configured")
        return FetchContext(
            workdir=workdir,
            proxy=egress.proxy,
            cookies=req.cookies,
            max_height=req.limits.max_video_height,
            preferred_language=req.preferred_language,
        )

    def _workdir(self) -> Path:
        return Path(tempfile.mkdtemp(prefix="job-", dir=self.settings.worker.workdir))

    # -- fetch --

    def fetch(self, req: FetchRequest) -> FetchResponse:
        started = time.monotonic()
        workdir = self._workdir()
        try:
            ctx = self._context(req, workdir)
            adapter = adapter_for(req.platform)
            probe = adapter.probe(req.url, ctx, req.hint)
            if probe.items:
                response = self._fetch_post(req, adapter, probe, ctx)
            else:
                video = self._process_video(req.media_id, None, adapter, probe, ctx, req)
                response = FetchResponse(metadata=probe.metadata, video=video)
            log.info(
                "fetch media_id=%s platform=%s status=ok duration=%.1fs",
                req.media_id,
                req.platform.value,
                time.monotonic() - started,
            )
            return response
        except FramescribeError as exc:
            log.info(
                "fetch media_id=%s platform=%s status=%s duration=%.1fs",
                req.media_id,
                req.platform.value,
                exc.code.value,
                time.monotonic() - started,
            )
            raise
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def _fetch_post(
        self, req: FetchRequest, adapter: FetchAdapter, probe: ProbeResult, ctx: FetchContext
    ) -> FetchResponse:
        images = []
        for item in probe.images:
            raw = get_bytes(item.url, ctx, item.headers)
            jpeg = media.scale_image(raw, req.limits.frame_max_edge)
            images.append(ImageOut(index=item.index, jpeg_b64=base64.b64encode(jpeg).decode()))
        children = []
        for item in probe.videos:
            child_id = child_media_id(req.media_id, item.index)
            children.append(
                self._process_video(child_id, item.index, adapter, item.probe, ctx, req)
            )
        probe.metadata.image_count = len(probe.items)
        return FetchResponse(metadata=probe.metadata, images=images, children=children)

    def _process_video(
        self,
        media_id: str,
        index: int | None,
        adapter: FetchAdapter,
        probe: ProbeResult,
        ctx: FetchContext,
        req: FetchRequest,
    ) -> VideoResult:
        limits = req.limits
        duration = probe.metadata.duration
        if duration and duration > limits.max_duration_seconds:
            raise FramescribeError(
                ErrorCode.TOO_LONG,
                f"media is {duration / 60:.0f} min, limit {limits.max_duration_seconds / 60:.0f}",
            )

        segments = None
        language = None
        if probe.subtitle:
            try:
                text = adapter.subtitle_text(probe.subtitle, ctx)
                segments = parse(text, probe.subtitle.ext) or None
                language = probe.subtitle.lang
            except FramescribeError as exc:
                if exc.code is ErrorCode.EGRESS_UNAVAILABLE:
                    raise
                segments = None

        local_file = self._keep_file(media_id, adapter, probe, ctx, duration)
        if local_file is None and probe.video_stream:
            self.cache.put_stream(media_id, probe.video_stream)

        source = TranscriptSource.PLATFORM
        if segments is None:
            source = TranscriptSource.LOCAL
            audio_src = local_file or adapter.download(probe, ctx, audio_only=True)
            wav = media.extract_audio(audio_src, ctx.workdir / f"{media_id}.wav")
            if not probe.metadata.duration:
                probe.metadata.duration = media.media_duration(wav)
            try:
                result = transcribe(self.chain, wav, req.preferred_language)
            finally:
                wav.unlink(missing_ok=True)
                if audio_src != local_file:
                    audio_src.unlink(missing_ok=True)
            segments, language = result.segments, result.language

        if not probe.metadata.duration and local_file:
            probe.metadata.duration = media.media_duration(local_file)
        return VideoResult(
            media_id=media_id,
            index=index,
            metadata=probe.metadata,
            segments=segments,
            transcript_source=source,
            language=language,
            cached=local_file is not None,
        )

    def _keep_file(
        self,
        media_id: str,
        adapter: FetchAdapter,
        probe: ProbeResult,
        ctx: FetchContext,
        duration: float | None,
    ) -> Path | None:
        """Download short media once at capped resolution and keep them in the cache."""
        if not self.cache.enabled:
            return None
        size = probe.combined_stream.filesize if probe.combined_stream else None
        if size is None and probe.video_stream and probe.video_stream.filesize:
            # Separate video and audio (DASH): the merged file is about their sum.
            audio = probe.audio_stream.filesize if probe.audio_stream else 0
            size = probe.video_stream.filesize + (audio or 0)
        if size is not None:
            short = size <= self.cache.entry_max_bytes
        else:
            short = bool(duration) and duration <= SHORT_FALLBACK_SECONDS
        if not short:
            return None
        ctx.max_filesize = self.cache.entry_max_bytes
        try:
            path = adapter.download(probe, ctx, audio_only=False)
        except FramescribeError as exc:
            if exc.code is ErrorCode.TOO_LONG:
                return None
            raise
        finally:
            ctx.max_filesize = None
        cached = self.cache.put_file(media_id, path)
        if cached is None:
            path.unlink(missing_ok=True)
        return cached

    # -- frames --

    def frames(self, req: FramesRequest) -> FramesResponse:
        if len(req.timestamps) > req.limits.frames_per_call:
            raise FramescribeError(
                ErrorCode.INVALID_REQUEST,
                f"at most {req.limits.frames_per_call} timestamps per call",
            )
        workdir = self._workdir()
        try:
            ctx = self._context(req, workdir)
            source: Path | StreamRef | None = None
            entry = self.cache.get(req.media_id)
            if entry is not None:
                source = entry.file or entry.stream
            reprobed = False
            fresh: tuple[FetchAdapter, ProbeResult] | None = None
            downloaded = False
            out: list[FrameOut] = []
            for ts in req.timestamps:
                for _attempt in range(3):
                    if source is None:
                        fresh = self._resolve_stream(req, ctx)
                        source = fresh[1].video_stream
                        reprobed = True
                    try:
                        jpeg = media.grab_frame(
                            source, ts, max_edge=req.limits.frame_max_edge, proxy=ctx.proxy
                        )
                        out.append(FrameOut(timestamp=ts, jpeg_b64=base64.b64encode(jpeg).decode()))
                        break
                    except FramescribeError as exc:
                        if exc.code is ErrorCode.EGRESS_UNAVAILABLE:
                            raise
                        rejected = exc.code is ErrorCode.UNAVAILABLE and isinstance(
                            source, StreamRef
                        )
                        if rejected and not reprobed:
                            # Expired or bound to an older egress IP: resolve once more.
                            self.cache.forget(req.media_id)
                            source = None
                            continue
                        if rejected and not downloaded:
                            # Some streams refuse direct reads but download fine through
                            # the platform tool; fetch the capped file once instead.
                            downloaded = True
                            if fresh is None:
                                fresh = self._resolve_stream(req, ctx)
                            file = self._download_for_frames(req.media_id, *fresh, ctx)
                            if file is not None:
                                source = file
                                continue
                        out.append(FrameOut(timestamp=ts, error=exc.code.value))
                        break
            return FramesResponse(frames=out)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def _resolve_stream(
        self, req: FramesRequest, ctx: FetchContext
    ) -> tuple[FetchAdapter, ProbeResult]:
        adapter = adapter_for(req.platform)
        probe = adapter.probe(req.url, ctx, req.hint)
        if req.item_index is not None:
            matches = [v.probe for v in probe.videos if v.index == req.item_index]
            if not matches:
                raise FramescribeError(ErrorCode.NOT_FOUND, "carousel item not found")
            probe = matches[0]
        if probe.video_stream is None:
            raise FramescribeError(ErrorCode.UNAVAILABLE, "no video stream")
        self.cache.put_stream(req.media_id, probe.video_stream)
        return adapter, probe

    def _download_for_frames(
        self, media_id: str, adapter: FetchAdapter, probe: ProbeResult, ctx: FetchContext
    ) -> Path | None:
        """Download the capped video; cached if it fits, else used for this call only."""
        ctx.max_filesize = self.cache.entry_max_bytes
        try:
            path = adapter.download(probe, ctx, audio_only=False)
        except FramescribeError as exc:
            if exc.code in (ErrorCode.TOO_LONG, ErrorCode.UNAVAILABLE, ErrorCode.FETCH_FAILED):
                return None
            raise
        finally:
            ctx.max_filesize = None
        self.cache.forget(media_id)
        return self.cache.put_file(media_id, path) or path

    def forget(self, media_ids: list[str]) -> int:
        removed = 0
        for media_id in media_ids:
            removed += self.cache.forget(media_id)
        return removed
