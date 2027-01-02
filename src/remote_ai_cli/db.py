"""SQLite persistence layer (M03).

The agent's source of truth: the sheet is only a view, SQLite survives
restarts and network loss (M12).

Key invariants (from main.md acceptance criteria):
- No duplicate commands (UNIQUE on command_id).
- Event sequences gapless per session (INTEGER PRIMARY KEY AUTOINCREMENT).
- Everything survives restart; WAL mode for concurrent reader safety.
"""

from __future__ import annotations

import sqlite3
import threading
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
    mode                TEXT NOT NULL DEFAULT '',  -- permission mode set by /mode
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
    sheet_row   INTEGER,                   -- transport row id
    waiting_approval TEXT                   -- approval this WAITING_APPROVAL command parks on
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
    synced     INTEGER NOT NULL DEFAULT 0,
    command_id TEXT NOT NULL DEFAULT ''    -- command whose reply this is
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
    decided_at  TEXT,
    -- Links a command-level approval to a live provider (mid-turn) request,
    -- so one decision answers both (S4 / B5).
    provider_approval_id TEXT NOT NULL DEFAULT ''
);
"""


class Database:
    """Thin SQLite wrapper with migrations, transactions and thread safety.

    B10: provider reader threads emit events while the main loop reads and
    writes; without a lock concurrent transactions interleave and corrupt
    state. Every operation goes through `self._lock`.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._lock = threading.RLock()
        self.migrate()

    def migrate(self) -> None:
        with self.transaction() as cur:
            cur.executescript(_SCHEMA)
            # Column additions for databases created before the column existed.
            existing = {row["name"] for row in cur.execute("PRAGMA table_info(commands)")}
            if "waiting_approval" not in existing:
                cur.execute("ALTER TABLE commands ADD COLUMN waiting_approval TEXT")
            approvals_cols = {row["name"] for row in cur.execute("PRAGMA table_info(approvals)")}
            if "provider_approval_id" not in approvals_cols:
                cur.execute(
                    "ALTER TABLE approvals ADD COLUMN provider_approval_id TEXT NOT NULL DEFAULT ''"
                )
            for table, column in (("events", "command_id"), ("sessions", "mode")):
                if column not in {r["name"] for r in cur.execute(f"PRAGMA table_info({table})")}:
                    cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
            cur.execute(
                "INSERT OR IGNORE INTO schema_meta (key, value) VALUES ('version', ?)",
                (str(SCHEMA_VERSION),),
            )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Cursor]:
        with self._lock:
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
        with self._lock:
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

    def set_meta(self, key: str, value: str) -> None:
        self.execute("INSERT OR REPLACE INTO schema_meta (key, value) VALUES (?, ?)", (key, value))

    def get_meta(self, key: str) -> str:
        row = self.one("SELECT value FROM schema_meta WHERE key = ?", (key,))
        return str(row["value"]) if row else ""

    def close(self) -> None:
        self._conn.close()

    def backup_to(self, dest: Path) -> None:
        """Consistent online backup (safe while agent runs)."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        using = sqlite3.connect(str(dest))
        try:
            with self._lock:
                self._conn.backup(using)
        finally:
            using.close()
