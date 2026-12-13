"""Tool logic, independent of the MCP transport.

Results are plain dicts plus JPEG bytes; ``mcp_server`` turns them into MCP content.
Text that comes from the platform (title, description, transcript) is always placed
under the ``untrusted`` key so the model can tell it apart from server data.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any

from ..common.errors import ErrorCode, FramescribeError
from ..common.models import MediaKind, Platform, Segment
from ..common.platforms import classify_url
from ..common.worker_api import FetchRequest, FramesRequest
from ..config import Limits
from .ratelimit import RateLimiter
from .store import MediaRecord, MediaStore, SessionStore, SettingsStore
from .worker_client import WorkerClient

log = logging.getLogger(__name__)

OUTLINE_CHUNK_SECONDS = 300


@dataclass
class ToolResult:
    data: dict[str, Any]
    images: list[tuple[str, bytes]] = field(default_factory=list)  # (label, jpeg)


class MediaService:
    def __init__(
        self,
        store: MediaStore,
        settings: SettingsStore,
        sessions: SessionStore,
        worker: WorkerClient,
        limiter: RateLimiter | None = None,
    ) -> None:
        self.store = store
        self.settings = settings
        self.sessions = sessions
        self.worker = worker
        self.limiter = limiter or RateLimiter()
        self._jobs: dict[str, asyncio.Task[None]] = {}

    @property
    def limits(self) -> Limits:
        return self.settings.limits()

    def _check_rate(self, key: str, capacity: int, per_seconds: float) -> None:
        if not self.limiter.allow(key, capacity, per_seconds):
            raise FramescribeError(ErrorCode.RATE_LIMITED, "server rate limit, try again later")

    def check_tool_rate(self) -> None:
        self._check_rate("tools", self.limits.tool_calls_per_minute, 60)

    # -- fetch_media --

    async def fetch_media(self, url: str, language: str | None = None) -> ToolResult:
        self.check_tool_rate()
        target = classify_url(url)
        limits = self.limits
        record = self.store.get_by_url(target.url)
        if record and record.status == "ready" and not _expired(record):
            return self._render(record, limits)
        if record and record.status == "error":
            # Report the failure of a background job once, then allow a new attempt.
            self.store.delete(record.id)
            raise FramescribeError(
                ErrorCode(record.error_code or "fetch_failed"), record.error_message or ""
            )
        if record and record.status == "ready":  # expired, not yet swept
            await self.forget_media(record.id)
            record = None

        if record is None:
            self._check_rate(
                f"fetch:{target.platform.value}", limits.fetches_per_platform_per_hour, 3600
            )
            hint = "short" if target.short_link else target.hint
            try:
                media_id = self.store.create_processing(target.url, target.platform, hint)
            except sqlite3.IntegrityError:  # concurrent call created it
                record = self.store.get_by_url(target.url)
                assert record
                media_id = record.id
        else:
            media_id = record.id

        task = self._jobs.get(media_id)
        if task is None or task.done():
            task = asyncio.create_task(self._run_fetch(media_id, language))
            self._jobs[media_id] = task
            task.add_done_callback(lambda _t, m=media_id: self._jobs.pop(m, None))

        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(
                asyncio.shield(task), timeout=limits.processing_threshold_seconds
            )
        record = self.store.get(media_id)
        if record is None:
            raise FramescribeError(ErrorCode.NOT_FOUND, "media was deleted")
        if record.status == "ready":
            return self._render(record, limits)
        if record.status == "error":
            self.store.delete(record.id)
            raise FramescribeError(
                ErrorCode(record.error_code or "fetch_failed"), record.error_message or ""
            )
        return ToolResult(
            {
                "status": "processing",
                "media_id": media_id,
                "message": "Still working on it. Call fetch_media again with the same URL "
                "in about 30 seconds.",
            }
        )

    async def _run_fetch(self, media_id: str, language: str | None) -> None:
        record = self.store.get(media_id)
        if record is None:
            return
        limits = self.limits
        req = FetchRequest(
            media_id=media_id,
            url=record.url,
            platform=record.platform,
            hint=record.hint,
            cookies=self.sessions.cookies(record.platform),
            limits=limits,
            preferred_language=language,
        )
        try:
            result = await self.worker.fetch(req)
        except FramescribeError as exc:
            if self.store.get(media_id):
                self.store.mark_error(media_id, exc.code.value, exc.message)
            self.sessions.record(record.platform, False, exc.code.value)
            return
        except Exception as exc:
            log.exception("fetch job failed media_id=%s", media_id)
            if self.store.get(media_id):
                self.store.mark_error(media_id, ErrorCode.FETCH_FAILED.value, type(exc).__name__)
            return
        if self.store.get(media_id) is None:  # forgotten while running
            await self.worker.forget([media_id] + [c.media_id for c in result.children])
            return
        self.store.save_result(media_id, result, limits.retention_hours)
        self.sessions.record(record.platform, True)

    def _render(self, record: MediaRecord, limits: Limits) -> ToolResult:
        meta = record.metadata
        assert meta is not None
        data: dict[str, Any] = {
            "status": "ready",
            "media_id": record.id,
            "platform": meta.platform.value,
            "kind": meta.kind.value,
            "duration_seconds": meta.duration,
            "published": meta.published.isoformat() if meta.published else None,
            "expires_at": _iso(record.expires_at),
        }
        untrusted: dict[str, Any] = {
            "title": meta.title,
            "author": meta.author,
            "description": meta.description,
        }
        images: list[tuple[str, bytes]] = []
        if meta.kind in (MediaKind.IMAGE, MediaKind.CAROUSEL):
            numbers = self.store.image_numbers(record.id)
            children = self.store.children(record.id)
            data["item_count"] = meta.image_count or len(numbers) + len(children)
            data["image_numbers"] = numbers
            shown = numbers[: limits.images_per_response]
            data["images_included"] = shown
            if len(numbers) > len(shown):
                data["more_images"] = "Request further images with get_frames(image_numbers=...)."
            for n in shown:
                jpeg = self.store.get_frame(record.id, "img", n)
                if jpeg:
                    images.append((f"image {n}", jpeg))
            data["videos"] = [
                {
                    "media_id": c.id,
                    "position": c.item_index,
                    "duration_seconds": c.metadata.duration if c.metadata else None,
                    "transcript_source": c.transcript_source,
                    "language": c.language,
                }
                for c in children
            ]
            if children:
                data["videos_note"] = (
                    "Videos in this post are separate media; use get_transcript and "
                    "get_frames with their media_id."
                )
        else:
            data["transcript_source"] = record.transcript_source
            data["language"] = record.language
            segments, truncated, next_start = _cap(record.segments, limits.transcript_max_chars)
            untrusted["transcript"] = [_seg(s) for s in segments]
            if truncated:
                data["transcript_truncated"] = True
                data["transcript_next_start"] = next_start
                untrusted["outline"] = _outline(record.segments)
                data["transcript_note"] = (
                    "Only the beginning is included. Read further with get_transcript("
                    "media_id, start=transcript_next_start) or pick a window from "
                    "untrusted.outline."
                )
        data["untrusted"] = untrusted
        return ToolResult(data, images)

    # -- get_transcript --

    async def get_transcript(
        self, media_id: str, start: float | None = None, end: float | None = None
    ) -> ToolResult:
        self.check_tool_rate()
        record = self._ready(media_id)
        lo = start or 0.0
        hi = end if end is not None else float("inf")
        window = [s for s in record.segments if s.end > lo and s.start < hi]
        segments, truncated, next_start = _cap(window, self.limits.transcript_max_chars)
        data: dict[str, Any] = {
            "media_id": media_id,
            "start": lo,
            "end": end,
            "untrusted": {"transcript": [_seg(s) for s in segments]},
        }
        if truncated:
            data["truncated"] = True
            data["next_start"] = next_start
        return ToolResult(data)

    # -- get_frames --

    async def get_frames(
        self,
        media_id: str,
        timestamps: list[float] | None = None,
        image_numbers: list[int] | None = None,
    ) -> ToolResult:
        self.check_tool_rate()
        limits = self.limits
        record = self._ready(media_id)
        timestamps = sorted({round(float(t), 1) for t in timestamps or []})
        numbers = sorted({int(n) for n in image_numbers or []})
        if not timestamps and not numbers:
            raise FramescribeError(ErrorCode.INVALID_REQUEST, "give timestamps or image_numbers")
        if len(timestamps) + len(numbers) > limits.frames_per_call:
            raise FramescribeError(
                ErrorCode.INVALID_REQUEST, f"at most {limits.frames_per_call} frames per call"
            )
        images: list[tuple[str, bytes]] = []
        errors: dict[str, str] = {}
        for n in numbers:
            jpeg = self.store.get_frame(media_id, "img", n)
            if jpeg:
                images.append((f"image {n}", jpeg))
            else:
                errors[f"image {n}"] = "not_found"

        if timestamps:
            meta = record.metadata
            if meta and meta.kind is not MediaKind.VIDEO:
                raise FramescribeError(
                    ErrorCode.INVALID_REQUEST,
                    "this post has no timeline; use image_numbers or a video's media_id",
                )
            duration = meta.duration if meta else None
            missing = []
            for t in timestamps:
                if t < 0 or (duration and t > duration):
                    errors[_label(t)] = "outside the media duration"
                elif jpeg := self.store.get_frame(media_id, "ts", t):
                    images.append((_label(t), jpeg))
                else:
                    missing.append(t)
            if missing:
                images += await self._fetch_frames(record, missing, limits, errors)

        data: dict[str, Any] = {"media_id": media_id, "frames": [label for label, _ in images]}
        if errors:
            data["errors"] = errors
        return ToolResult(data, images)

    async def _fetch_frames(
        self, record: MediaRecord, timestamps: list[float], limits: Limits, errors: dict[str, str]
    ) -> list[tuple[str, bytes]]:
        req = FramesRequest(
            media_id=record.id,
            url=record.url,
            platform=record.platform,
            hint=record.hint,
            cookies=self.sessions.cookies(record.platform),
            limits=limits,
            item_index=record.item_index,
            timestamps=timestamps,
        )
        result = await self.worker.frames(req)
        out = []
        for frame in result.frames:
            label = _label(frame.timestamp)
            if frame.jpeg_b64:
                jpeg = base64.b64decode(frame.jpeg_b64)
                self.store.put_frame(record.id, "ts", frame.timestamp, jpeg)
                out.append((label, jpeg))
            else:
                errors[label] = frame.error or "failed"
        return out

    # -- forget_media --

    async def forget_media(self, media_id: str) -> ToolResult:
        record = self.store.get(media_id)
        if record is None:
            raise FramescribeError(ErrorCode.NOT_FOUND, "unknown media_id")
        root = record.parent_id or record.id
        task = self._jobs.pop(root, None)
        if task and not task.done():
            task.cancel()
        ids = self.store.delete(root)
        await self.worker.forget(ids)
        return ToolResult({"media_id": media_id, "deleted": ids, "status": "deleted"})

    async def run_canary(self, platform: Platform, url: str) -> dict[str, Any]:
        """Fetch a known URL end to end without storing anything."""
        target = classify_url(url)
        started = time.time()
        req = FetchRequest(
            media_id=f"canary-{platform.value}",
            url=target.url,
            platform=target.platform,
            hint="short" if target.short_link else target.hint,
            cookies=self.sessions.cookies(target.platform),
            limits=self.limits,
        )
        try:
            result = await self.worker.fetch(req)
            ok = bool(result.video and result.video.segments) or bool(result.images)
            status = {"ok": ok, "error": None if ok else "empty result"}
        except FramescribeError as exc:
            status = {"ok": False, "error": exc.code.value}
        await self.worker.forget([req.media_id])
        status.update(
            {
                "platform": platform.value,
                "checked_at": started,
                "seconds": round(time.time() - started, 1),
            }
        )
        self.settings.db.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (f"canary:{platform.value}", json.dumps(status)),
        )
        if not status["ok"]:
            log.warning("canary platform=%s failed: %s", platform.value, status["error"])
        return status

    def canary_results(self) -> dict[str, dict[str, Any]]:
        rows = self.settings.db.all("SELECT key, value FROM settings WHERE key LIKE 'canary:%'")
        return {r["key"].split(":", 1)[1]: json.loads(r["value"]) for r in rows}

    async def sweep_expired(self) -> int:
        ids = self.store.expired()
        for media_id in ids:
            with contextlib.suppress(FramescribeError):
                await self.forget_media(media_id)
        # Jobs lost to a restart leave "processing" rows behind.
        for media_id in self.store.stale_processing(time.time() - 3 * 3600):
            if media_id not in self._jobs:
                self.store.delete(media_id)
        return len(ids)

    def _ready(self, media_id: str) -> MediaRecord:
        record = self.store.get(media_id)
        if record is None or _expired(record):
            raise FramescribeError(
                ErrorCode.NOT_FOUND, "unknown or expired media_id; call fetch_media again"
            )
        if record.status != "ready":
            raise FramescribeError(ErrorCode.INVALID_REQUEST, "media is still processing")
        return record


def _expired(record: MediaRecord) -> bool:
    return bool(record.expires_at and record.expires_at < time.time())


def _iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    from datetime import UTC, datetime

    return datetime.fromtimestamp(ts, tz=UTC).isoformat(timespec="seconds")


def _seg(s: Segment) -> dict[str, Any]:
    return {"start": round(s.start, 1), "end": round(s.end, 1), "text": s.text}


def _label(t: float) -> str:
    return f"t={t:.1f}s"


def _cap(segments: list[Segment], max_chars: int) -> tuple[list[Segment], bool, float | None]:
    out: list[Segment] = []
    used = 0
    for i, s in enumerate(segments):
        used += len(s.text) + 30  # rough JSON overhead per segment
        if used > max_chars and out:
            return out, True, segments[i].start
        out.append(s)
    return out, False, None


def _outline(segments: list[Segment]) -> list[dict[str, Any]]:
    """One entry per five minutes: time window and the first words spoken in it."""
    outline: list[dict[str, Any]] = []
    for s in segments:
        bucket = int(s.start // OUTLINE_CHUNK_SECONDS)
        if not outline or outline[-1]["_b"] != bucket:
            outline.append({"_b": bucket, "start": round(s.start, 1), "first_words": s.text[:80]})
        outline[-1]["end"] = round(s.end, 1)
    for entry in outline:
        del entry["_b"]
    return outline


__all__ = ["MediaService", "Platform", "ToolResult"]
