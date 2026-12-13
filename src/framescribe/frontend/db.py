"""SQLite storage (WAL, one writer). No own encryption: deleting means deleting rows.

Schema changes are appended to ``MIGRATIONS``; ``PRAGMA user_version`` tracks the level.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

MIGRATIONS: list[str] = [
    # 1: media, transcripts, frames, settings, platform sessions
    """
    CREATE TABLE media (
        id TEXT PRIMARY KEY,
        url TEXT NOT NULL,
        platform TEXT NOT NULL,
        hint TEXT,
        parent_id TEXT REFERENCES media(id) ON DELETE CASCADE,
        item_index INTEGER,
        status TEXT NOT NULL,             -- processing | ready | error
        error_code TEXT,
        error_message TEXT,
        metadata TEXT,                    -- JSON MediaMetadata
        transcript TEXT,                  -- JSON list of segments
        transcript_source TEXT,
        language TEXT,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        expires_at REAL
    );
    CREATE UNIQUE INDEX media_url ON media(url) WHERE parent_id IS NULL;
    CREATE INDEX media_parent ON media(parent_id);
    CREATE INDEX media_expires ON media(expires_at);
    CREATE TABLE frames (
        media_id TEXT NOT NULL REFERENCES media(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,               -- 'ts' (timestamp) | 'img' (image number)
        position REAL NOT NULL,
        jpeg BLOB NOT NULL,
        created_at REAL NOT NULL,
        PRIMARY KEY (media_id, kind, position)
    );
    CREATE TABLE settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    CREATE TABLE platform_sessions (
        platform TEXT PRIMARY KEY,
        cookies TEXT NOT NULL,
        updated_at REAL NOT NULL,
        expires_at REAL,
        last_success_at REAL,
        last_error TEXT,
        last_error_at REAL
    );
    """,
    # 2: authentication
    """
    CREATE TABLE auth_state (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    CREATE TABLE passkeys (
        credential_id TEXT PRIMARY KEY,   -- base64url
        public_key BLOB NOT NULL,
        sign_count INTEGER NOT NULL,
        transports TEXT,
        name TEXT NOT NULL,
        created_at REAL NOT NULL,
        last_used_at REAL
    );
    CREATE TABLE web_sessions (
        token_hash TEXT PRIMARY KEY,
        created_at REAL NOT NULL,
        expires_at REAL NOT NULL
    );
    CREATE TABLE oauth_tokens (
        token_hash TEXT PRIMARY KEY,
        kind TEXT NOT NULL,               -- code | access | refresh
        client_id TEXT NOT NULL,
        family TEXT NOT NULL,             -- one authorization; rotation keeps it
        scopes TEXT NOT NULL,
        resource TEXT,
        data TEXT,                        -- JSON: PKCE and redirect for codes
        created_at REAL NOT NULL,
        expires_at REAL NOT NULL,
        used_at REAL                      -- refresh tokens: rotated away
    );
    CREATE INDEX oauth_tokens_family ON oauth_tokens(family);
    CREATE TABLE gateway_access (
        id TEXT PRIMARY KEY,              -- client_id for client credentials
        kind TEXT NOT NULL,               -- client_credentials | static_token
        name TEXT NOT NULL,
        secret_hash TEXT NOT NULL,
        allowed_networks TEXT,            -- JSON list of CIDRs (static tokens)
        created_at REAL NOT NULL,
        rotated_at REAL,
        last_used_at REAL
    );
    """,
]


class Database:
    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA secure_delete=ON")  # overwrite deleted content
            self._migrate()

    def _migrate(self) -> None:
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        for level, script in enumerate(MIGRATIONS[version:], start=version + 1):
            self._conn.executescript(f"BEGIN; {script}; PRAGMA user_version={level}; COMMIT;")

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def execute(self, sql: str, params: tuple[Any, ...] | dict[str, Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def one(self, sql: str, params: tuple[Any, ...] | dict[str, Any] = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def all(self, sql: str, params: tuple[Any, ...] | dict[str, Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def close(self) -> None:
        with self._lock:
            self._conn.close()
