"""Repositories on top of the database."""

from __future__ import annotations

import base64
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any

from ..common.models import MediaMetadata, Platform, Segment
from ..common.worker_api import FetchResponse, VideoResult
from ..config import Limits
from .db import Database


def new_media_id() -> str:
    return "m" + secrets.token_hex(6)


@dataclass
class MediaRecord:
    id: str
    url: str
    platform: Platform
    hint: str | None
    parent_id: str | None
    item_index: int | None
    status: str
    error_code: str | None
    error_message: str | None
    metadata: MediaMetadata | None
    segments: list[Segment]
    transcript_source: str | None
    language: str | None
    expires_at: float | None

    @classmethod
    def from_row(cls, row: Any) -> MediaRecord:
        meta = MediaMetadata.model_validate_json(row["metadata"]) if row["metadata"] else None
        segs = [Segment(**s) for s in json.loads(row["transcript"])] if row["transcript"] else []
        return cls(
            id=row["id"],
            url=row["url"],
            platform=Platform(row["platform"]),
            hint=row["hint"],
            parent_id=row["parent_id"],
            item_index=row["item_index"],
            status=row["status"],
            error_code=row["error_code"],
            error_message=row["error_message"],
            metadata=meta,
            segments=segs,
            transcript_source=row["transcript_source"],
            language=row["language"],
            expires_at=row["expires_at"],
        )


class MediaStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    def get(self, media_id: str) -> MediaRecord | None:
        row = self.db.one("SELECT * FROM media WHERE id = ?", (media_id,))
        return MediaRecord.from_row(row) if row else None

    def get_by_url(self, url: str) -> MediaRecord | None:
        row = self.db.one("SELECT * FROM media WHERE url = ? AND parent_id IS NULL", (url,))
        return MediaRecord.from_row(row) if row else None

    def children(self, media_id: str) -> list[MediaRecord]:
        rows = self.db.all(
            "SELECT * FROM media WHERE parent_id = ? ORDER BY item_index", (media_id,)
        )
        return [MediaRecord.from_row(r) for r in rows]

    def create_processing(self, url: str, platform: Platform, hint: str | None) -> str:
        media_id = new_media_id()
        now = time.time()
        self.db.execute(
            "INSERT INTO media (id, url, platform, hint, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'processing', ?, ?)",
            (media_id, url, platform.value, hint, now, now),
        )
        return media_id

    def save_result(self, media_id: str, result: FetchResponse, retention_hours: float) -> None:
        now = time.time()
        expires = now + retention_hours * 3600
        video = result.video
        with self.db.tx() as c:
            c.execute(
                "UPDATE media SET status='ready', metadata=?, transcript=?, transcript_source=?, "
                "language=?, updated_at=?, expires_at=?, error_code=NULL, error_message=NULL "
                "WHERE id=?",
                (
                    result.metadata.model_dump_json(),
                    _segments_json(video) if video else None,
                    video.transcript_source.value if video and video.transcript_source else None,
                    video.language if video else None,
                    now,
                    expires,
                    media_id,
                ),
            )
            row = c.execute(
                "SELECT url, platform, hint FROM media WHERE id=?", (media_id,)
            ).fetchone()
            for child in result.children:
                c.execute(
                    "INSERT OR REPLACE INTO media (id, url, platform, hint, parent_id, item_index, "
                    "status, metadata, transcript, transcript_source, language, created_at, "
                    "updated_at, expires_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'ready', ?, ?, ?, ?, ?, ?, ?)",
                    (
                        child.media_id,
                        row["url"],
                        row["platform"],
                        row["hint"],
                        media_id,
                        child.index,
                        child.metadata.model_dump_json(),
                        _segments_json(child),
                        child.transcript_source.value if child.transcript_source else None,
                        child.language,
                        now,
                        now,
                        expires,
                    ),
                )
            for image in result.images:
                c.execute(
                    "INSERT OR REPLACE INTO frames (media_id, kind, position, jpeg, created_at) "
                    "VALUES (?, 'img', ?, ?, ?)",
                    (media_id, float(image.index), base64.b64decode(image.jpeg_b64), now),
                )

    def mark_error(self, media_id: str, code: str, message: str) -> None:
        self.db.execute(
            "UPDATE media SET status='error', error_code=?, error_message=?, updated_at=? "
            "WHERE id=?",
            (code, message, time.time(), media_id),
        )

    def delete(self, media_id: str) -> list[str]:
        """Delete a media with its children and frames. Returns all deleted ids."""
        with self.db.tx() as c:
            ids = [media_id] + [
                r["id"] for r in c.execute("SELECT id FROM media WHERE parent_id=?", (media_id,))
            ]
            c.execute("DELETE FROM media WHERE id=? OR parent_id=?", (media_id, media_id))
        return ids

    def expired(self, now: float | None = None) -> list[str]:
        rows = self.db.all(
            "SELECT id FROM media WHERE parent_id IS NULL AND expires_at IS NOT NULL "
            "AND expires_at < ?",
            (now or time.time(),),
        )
        return [r["id"] for r in rows]

    def stale_processing(self, older_than: float) -> list[str]:
        rows = self.db.all(
            "SELECT id FROM media WHERE status='processing' AND updated_at < ?", (older_than,)
        )
        return [r["id"] for r in rows]

    # -- frames --

    def get_frame(self, media_id: str, kind: str, position: float) -> bytes | None:
        row = self.db.one(
            "SELECT jpeg FROM frames WHERE media_id=? AND kind=? AND position=?",
            (media_id, kind, float(position)),
        )
        return bytes(row["jpeg"]) if row else None

    def put_frame(self, media_id: str, kind: str, position: float, jpeg: bytes) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO frames (media_id, kind, position, jpeg, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (media_id, kind, float(position), jpeg, time.time()),
        )

    def image_numbers(self, media_id: str) -> list[int]:
        rows = self.db.all(
            "SELECT position FROM frames WHERE media_id=? AND kind='img' ORDER BY position",
            (media_id,),
        )
        return [int(r["position"]) for r in rows]

    def counts(self) -> dict[str, int]:
        row = self.db.one(
            "SELECT (SELECT COUNT(*) FROM media WHERE parent_id IS NULL) AS media, "
            "(SELECT COUNT(*) FROM frames) AS frames"
        )
        return {"media": row["media"], "frames": row["frames"]} if row else {}


def _segments_json(video: VideoResult) -> str:
    return json.dumps([s.model_dump() for s in video.segments], ensure_ascii=False)


class SettingsStore:
    """Runtime overrides of the configured limits, set on the admin page."""

    KEY = "limits"

    def __init__(self, db: Database, defaults: Limits) -> None:
        self.db = db
        self.defaults = defaults

    def overrides(self) -> dict[str, Any]:
        row = self.db.one("SELECT value FROM settings WHERE key=?", (self.KEY,))
        return json.loads(row["value"]) if row else {}

    def limits(self) -> Limits:
        return self.defaults.model_copy(update=self.overrides())

    def set_overrides(self, values: dict[str, Any]) -> Limits:
        merged = Limits.model_validate({**self.defaults.model_dump(), **values})
        changed = {k: v for k, v in merged.model_dump().items() if v != getattr(self.defaults, k)}
        self.db.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (self.KEY, json.dumps(changed)),
        )
        return merged


@dataclass
class PlatformSession:
    platform: Platform
    cookies: str
    updated_at: float
    expires_at: float | None
    last_success_at: float | None
    last_error: str | None
    last_error_at: float | None


class SessionStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    def get(self, platform: Platform) -> PlatformSession | None:
        row = self.db.one("SELECT * FROM platform_sessions WHERE platform=?", (platform.value,))
        if not row:
            return None
        return PlatformSession(
            Platform(row["platform"]),
            row["cookies"],
            row["updated_at"],
            row["expires_at"],
            row["last_success_at"],
            row["last_error"],
            row["last_error_at"],
        )

    def cookies(self, platform: Platform) -> str | None:
        s = self.get(platform)
        return s.cookies if s else None

    def put(self, platform: Platform, cookies: str) -> PlatformSession:
        expires = cookie_expiry(cookies)
        self.db.execute(
            "INSERT INTO platform_sessions (platform, cookies, updated_at, expires_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(platform) DO UPDATE SET cookies=excluded.cookies, "
            "updated_at=excluded.updated_at, expires_at=excluded.expires_at, last_error=NULL, "
            "last_error_at=NULL",
            (platform.value, cookies, time.time(), expires),
        )
        session = self.get(platform)
        assert session
        return session

    def delete(self, platform: Platform) -> None:
        self.db.execute("DELETE FROM platform_sessions WHERE platform=?", (platform.value,))

    def record(self, platform: Platform, ok: bool, error: str | None = None) -> None:
        if ok:
            self.db.execute(
                "UPDATE platform_sessions SET last_success_at=? WHERE platform=?",
                (time.time(), platform.value),
            )
        else:
            self.db.execute(
                "UPDATE platform_sessions SET last_error=?, last_error_at=? WHERE platform=?",
                (error, time.time(), platform.value),
            )


# Cookies that carry the login on each platform; their expiry is the session's expiry.
AUTH_COOKIES = {"sessionid", "sessionid_ss", "SAPISID", "__Secure-3PSID", "SID", "sid_tt"}


def cookie_expiry(netscape: str) -> float | None:
    """Earliest expiry of the authentication cookies in a Netscape cookies.txt."""
    expiries = []
    for line in netscape.splitlines():
        line = line.removeprefix("#HttpOnly_")
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7 and parts[5] in AUTH_COOKIES:
            try:
                value = float(parts[4])
            except ValueError:
                continue
            if value > 0:
                expiries.append(value)
    return min(expiries) if expiries else None


def validate_cookies(text: str) -> str:
    """Accept only Netscape cookies.txt content; normalise line endings."""
    text = text.replace("\r\n", "\n").strip() + "\n"
    rows = [
        line
        for line in text.splitlines()
        if line.strip() and (not line.startswith("#") or line.startswith("#HttpOnly_"))
    ]
    if not rows or any(len(r.split("\t")) < 7 for r in rows):
        raise ValueError("not a Netscape cookies.txt export")
    return text
