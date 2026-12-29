"""Repositories: typed access over the Database for commands, events, sessions."""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from remote_ai_cli.db import Database

STATUS_PENDING = "PENDING"
STATUS_CLAIMED = "CLAIMED"
STATUS_DONE = "DONE"
STATUS_FAILED = "FAILED"
STATUS_EXPIRED = "EXPIRED"


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class LocalCommand:
    command_id: str
    created_at: str
    host_id: str
    session_id: str
    action: str
    payload: dict[str, Any]
    status: str
    sheet_row: int | None = None  # row in COMMANDS sheet, for status mirroring


class CommandRepository:
    """Command persistence with idempotent insert (UNIQUE command_id)."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def upsert_from_sheet(
        self,
        command_id: str,
        created_at: str,
        host_id: str,
        session_id: str,
        action: str,
        payload: dict[str, Any],
        sheet_row: int | None = None,
    ) -> bool:
        """Insert if new; return True if this call inserted it (idempotency)."""
        cur = self.db.execute(
            """INSERT OR IGNORE INTO commands
               (command_id, created_at, host_id, session_id, action, payload, status, sheet_row)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                command_id,
                created_at,
                host_id,
                session_id,
                action,
                json.dumps(payload),
                STATUS_PENDING,
                sheet_row,
            ),
        )
        return cur.rowcount > 0

    def fetch_pending(self, host_id: str, ttl_seconds: int) -> list[LocalCommand]:
        """Pending, unexpired commands for this host. Marks older ones EXPIRED."""
        cutoff = datetime.fromtimestamp(time.time() - ttl_seconds, tz=UTC).isoformat()
        self.db.execute(
            """UPDATE commands SET status = ?
               WHERE host_id = ? AND status = ? AND created_at < ?""",
            (STATUS_EXPIRED, host_id, STATUS_PENDING, cutoff),
        )
        rows = self.db.query(
            """SELECT * FROM commands
               WHERE host_id = ? AND status = ? AND created_at >= ?
               ORDER BY created_at""",
            (host_id, STATUS_PENDING, cutoff),
        )
        return [self._row_to_cmd(r) for r in rows]

    def claim(self, command_id: str, host_id: str) -> bool:
        """Conditional update: only PENDING -> CLAIMED wins (double-exec guard)."""
        cur = self.db.execute(
            """UPDATE commands SET status = ?, claimed_by = ?, claimed_at = ?
               WHERE command_id = ? AND status = ?""",
            (STATUS_CLAIMED, host_id, _now(), command_id, STATUS_PENDING),
        )
        return cur.rowcount > 0

    def finish(self, command_id: str, status: str, error: str = "") -> None:
        self.db.execute(
            """UPDATE commands SET status = ?, finished_at = ?, error = ?
               WHERE command_id = ?""",
            (status, _now(), error[:4000], command_id),
        )

    @staticmethod
    def _row_to_cmd(row: sqlite3.Row) -> LocalCommand:
        return LocalCommand(
            command_id=row["command_id"],
            created_at=row["created_at"],
            host_id=row["host_id"],
            session_id=row["session_id"],
            action=row["action"],
            payload=json.loads(row["payload"]),
            status=row["status"],
            sheet_row=row["sheet_row"],
        )


class EventRepository:
    """Gapless event log; tracks sync state for pending-output recovery (M12)."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def append(
        self,
        event_id: str,
        host_id: str,
        session_id: str,
        stream: str,
        chunk: str,
        command_id: str = "",
    ) -> int:
        cur = self.db.execute(
            """INSERT OR IGNORE INTO events
               (event_id, host_id, session_id, stream, chunk, ts, synced, command_id)
               VALUES (?, ?, ?, ?, ?, ?, 0, ?)""",
            (event_id, host_id, session_id, stream, chunk, _now(), command_id),
        )
        if cur.rowcount == 0:
            # Duplicate event_id (retry/redelivery): dedupe, return existing seq.
            row = self.db.one("SELECT seq FROM events WHERE event_id = ?", (event_id,))
            return int(row["seq"]) if row else -1
        return cur.lastrowid or -1

    def unsynced(self, limit: int = 200) -> list[sqlite3.Row]:
        return self.db.query("SELECT * FROM events WHERE synced = 0 ORDER BY seq LIMIT ?", (limit,))

    def mark_synced(self, seqs: list[int]) -> None:
        if not seqs:
            return
        marks = ",".join("?" * len(seqs))
        self.db.execute(f"UPDATE events SET synced = 1 WHERE seq IN ({marks})", tuple(seqs))

    def purge_older_than(self, days: int) -> int:
        cutoff = datetime.fromtimestamp(time.time() - days * 86400, tz=UTC).isoformat()
        cur = self.db.execute("DELETE FROM events WHERE synced = 1 AND ts < ?", (cutoff,))
        return cur.rowcount


class SessionRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def upsert(
        self,
        session_id: str,
        host_id: str,
        project_id: str,
        provider: str,
        title: str = "",
        status: str = "CREATING",
        provider_session_id: str | None = None,
    ) -> None:
        now = _now()
        self.db.execute(
            """INSERT INTO sessions
               (session_id, host_id, project_id, provider, status, title,
                provider_session_id, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(session_id) DO UPDATE SET
                 status = excluded.status,
                 title = CASE
                   WHEN excluded.title != '' THEN excluded.title
                   ELSE sessions.title END,
                 provider_session_id = COALESCE(
                   excluded.provider_session_id, sessions.provider_session_id),
                 updated_at = excluded.updated_at""",
            (
                session_id,
                host_id,
                project_id,
                provider,
                status,
                title,
                provider_session_id,
                now,
                now,
            ),
        )

    def set_status(self, session_id: str, status: str) -> None:
        self.db.execute(
            "UPDATE sessions SET status = ?, updated_at = ? WHERE session_id = ?",
            (status, _now(), session_id),
        )

    def get(self, session_id: str) -> sqlite3.Row | None:
        return self.db.one("SELECT * FROM sessions WHERE session_id = ?", (session_id,))

    def list_active(self, host_id: str) -> list[sqlite3.Row]:
        return self.db.query(
            "SELECT * FROM sessions WHERE host_id = ? AND status != 'CLOSED' ORDER BY created_at",
            (host_id,),
        )

    def is_project_allowed(self, project_id: str) -> bool:
        row = self.db.one("SELECT allowed FROM projects WHERE project_id = ?", (project_id,))
        return bool(row and row["allowed"])

    def count_live(self, host_id: str) -> int:
        """Sessions that consume a slot against max_sessions (B9): anything
        that is not CLOSED/ERROR — dead sessions free their slot."""
        row = self.db.one(
            """SELECT COUNT(*) AS c FROM sessions
               WHERE host_id = ? AND status NOT IN ('CLOSED', 'ERROR')""",
            (host_id,),
        )
        return int(row["c"]) if row else 0
