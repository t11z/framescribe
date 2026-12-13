"""Working cache for raw media (architecture doc, "Entwurf des Arbeitscache").

A pure optimisation: a hit saves a platform request, a miss falls back to fetching
again. Short videos are kept as files (in tmpfs by default), long videos only as their
resolved stream URLs. Never holds platform sessions, audio after transcription or
transcripts. Keyed by media_id, sliding and hard expiry, size limits, LRU eviction.
"""

from __future__ import annotations

import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..config import CacheSettings
from .fetch.base import StreamRef


@dataclass
class CacheEntry:
    media_id: str
    file: Path | None = None
    stream: StreamRef | None = None
    size: int = 0
    created: float = field(default_factory=time.monotonic)
    last_access: float = field(default_factory=time.monotonic)


class MediaCache:
    def __init__(self, cfg: CacheSettings, clock=time.monotonic) -> None:  # type: ignore[no-untyped-def]
        self.cfg = cfg
        self.clock = clock
        self._entries: dict[str, CacheEntry] = {}
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0
        if self.enabled:
            cfg.dir.mkdir(parents=True, exist_ok=True)

    @property
    def enabled(self) -> bool:
        return self.cfg.sliding_seconds > 0

    @property
    def entry_max_bytes(self) -> int:
        return self.cfg.entry_max_mb * 1024 * 1024

    @property
    def total_max_bytes(self) -> int:
        return self.cfg.total_max_mb * 1024 * 1024

    def _expired(self, e: CacheEntry, now: float) -> bool:
        if now - e.last_access > self.cfg.sliding_seconds:
            return True
        if now - e.created > self.cfg.hard_seconds:
            return True
        return bool(e.stream and e.stream.expires_at and e.stream.expires_at < time.time() + 60)

    def get(self, media_id: str) -> CacheEntry | None:
        with self._lock:
            self._sweep_locked()
            e = self._entries.get(media_id)
            if e is None:
                self.misses += 1
                return None
            if e.file is not None and not e.file.exists():
                self._drop_locked(media_id)
                self.misses += 1
                return None
            e.last_access = self.clock()
            self.hits += 1
            return e

    def path_for(self, media_id: str, suffix: str) -> Path:
        safe = "".join(c for c in media_id if c.isalnum() or c in "-_")
        return self.cfg.dir / f"{safe}{suffix}"

    def put_file(self, media_id: str, source: Path) -> Path | None:
        """Move ``source`` into the cache. Returns the cached path or None if it does not fit."""
        if not self.enabled:
            return None
        size = source.stat().st_size
        if size > self.entry_max_bytes or size > self.total_max_bytes:
            return None
        target = self.path_for(media_id, source.suffix)
        with self._lock:
            self._drop_locked(media_id)
            self._make_room_locked(size)
            shutil.move(str(source), target)
            self._entries[media_id] = CacheEntry(
                media_id, file=target, size=size, created=self.clock(), last_access=self.clock()
            )
        return target

    def put_stream(self, media_id: str, stream: StreamRef) -> None:
        if not self.enabled:
            return
        with self._lock:
            existing = self._entries.get(media_id)
            if existing and existing.file:
                return  # a file beats a stream URL
            self._entries[media_id] = CacheEntry(
                media_id, stream=stream, created=self.clock(), last_access=self.clock()
            )

    def forget(self, media_id: str) -> bool:
        with self._lock:
            return self._drop_locked(media_id)

    def clear(self) -> None:
        with self._lock:
            for media_id in list(self._entries):
                self._drop_locked(media_id)

    def sweep(self) -> int:
        with self._lock:
            return self._sweep_locked()

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "entries": len(self._entries),
                "bytes": sum(e.size for e in self._entries.values()),
                "hits": self.hits,
                "misses": self.misses,
            }

    # -- internals, lock held --

    def _sweep_locked(self) -> int:
        now = self.clock()
        expired = [k for k, e in self._entries.items() if self._expired(e, now)]
        for k in expired:
            self._drop_locked(k)
        return len(expired)

    def _make_room_locked(self, size: int) -> None:
        used = sum(e.size for e in self._entries.values())
        for e in sorted(self._entries.values(), key=lambda e: e.last_access):
            if used + size <= self.total_max_bytes:
                break
            if e.file is not None:
                used -= e.size
                self._drop_locked(e.media_id)

    def _drop_locked(self, media_id: str) -> bool:
        e = self._entries.pop(media_id, None)
        if e is None:
            return False
        if e.file is not None:
            e.file.unlink(missing_ok=True)
        return True
