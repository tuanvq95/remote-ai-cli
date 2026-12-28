"""SQLite persistence layer (M03).

Tables mirror the Sheets protocol but are the agent's source of truth:
Sheets is the transport; SQLite survives restarts and network loss (M12).

Key invariants (from main.md acceptance criteria):
- No duplicate commands (UNIQUE on command_id).
- Event sequences gapless per session (INTEGER PRIMARY KEY AUTOINCREMENT).
- Everything survives restart; WAL mode for concurrent reader safety.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hosts (
    host_id        TEXT PRIMARY KEY,
    name           TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'OFFLINE',
    last_heartbeat TEXT,
    agent_version  TEXT,
    registered_at  TEXT
);

CREATE TABLE IF NOT EXISTS projects (
    project_id  TEXT PRIMARY KEY,
    host_id     TEXT NOT NULL,
    name        TEXT NOT NULL DEFAULT '',
    working_dir TEXT NOT NULL,
    allowed     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS sessions (
    session_id          TEXT PRIMARY KEY,
    host_id             TEXT NOT NULL,
    project_id          TEXT NOT NULL,
    provider            TEXT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'CREATING',
    title               TEXT NOT NULL DEFAULT '',
    provider_session_id TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_host ON sessions(host_id, status);

CREATE TABLE IF NOT EXISTS commands (
    command_id  TEXT PRIMARY KEY,          -- idempotency key (E2E-14)
    created_at  TEXT NOT NULL,
    host_id     TEXT NOT NULL,
    session_id  TEXT NOT NULL DEFAULT '',
    action      TEXT NOT NULL,
    payload     TEXT NOT NULL DEFAULT '{}',
    status      TEXT NOT NULL DEFAULT 'PENDING',
    claimed_by  TEXT,
    claimed_at  TEXT,
    finished_at TEXT,
    error       TEXT NOT NULL DEFAULT '',
    sheet_row   INTEGER                    -- row in COMMANDS sheet (status mirroring)
);
CREATE INDEX IF NOT EXISTS idx_commands_poll
    ON commands(host_id, status, created_at);

CREATE TABLE IF NOT EXISTS events (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,  -- gapless per-DB ordering
    event_id   TEXT UNIQUE NOT NULL,
    host_id    TEXT NOT NULL,
    session_id TEXT NOT NULL DEFAULT '',
    stream     TEXT NOT NULL,
    chunk      TEXT NOT NULL,
    ts         TEXT NOT NULL,
    synced     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_events_unsynced ON events(synced, seq);

CREATE TABLE IF NOT EXISTS approvals (
    approval_id TEXT PRIMARY KEY,
    created_at  TEXT NOT NULL,
    host_id     TEXT NOT NULL,
    session_id  TEXT NOT NULL DEFAULT '',
    command_id  TEXT NOT NULL DEFAULT '',
    action      TEXT NOT NULL,
    detail      TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'PENDING',
    decided_by  TEXT,
    decided_at  TEXT
);

CREATE TABLE IF NOT EXISTS sync_checkpoints (
    channel     TEXT PRIMARY KEY,   -- e.g. 'events', 'commands'
    last_seq    INTEGER NOT NULL DEFAULT 0,
    updated_at  TEXT
);
"""


class Database:
    """Thin SQLite wrapper with migrations and transaction support."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self.migrate()

    def migrate(self) -> None:
        with self.transaction() as cur:
            cur.executescript(_SCHEMA)
            cur.execute(
                "INSERT OR IGNORE INTO schema_meta (key, value) VALUES ('version', ?)",
                (str(SCHEMA_VERSION),),
            )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Cursor]:
        cur = self._conn.cursor()
        try:
            yield cur
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise
        finally:
            cur.close()

    def execute(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> sqlite3.Cursor:
        with self.transaction() as cur:
            return cur.execute(sql, params)

    def query(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> list[sqlite3.Row]:
        cur = self._conn.execute(sql, params)
        try:
            return cur.fetchall()
        finally:
            cur.close()

    def one(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> sqlite3.Row | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def close(self) -> None:
        self._conn.close()

    def backup_to(self, dest: Path) -> None:
        """Consistent online backup (safe while agent runs)."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        using = sqlite3.connect(str(dest))
        try:
            self._conn.backup(using)
        finally:
            using.close()
