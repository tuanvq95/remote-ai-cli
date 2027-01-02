"""Approval workflow (M11): approve/deny sensitive actions before they run.

Two approval surfaces, both answered with /ok or /no:
1. Command-level: AgentCore can require approval for configured sensitive
   actions (approve_actions) before dispatching. The command is parked while
   its approval is PENDING.
2. Provider-level: Codex app-server asks for command/file-change approvals
   mid-turn (spike s6). Those flow through ProviderEvent(kind="approval_request")
   and are answered via SessionManager.approve / provider.resolve_approval.

Every decision is written to the approvals table (SQLite truth) and mirrored
to the sheet.
"""

from __future__ import annotations

import logging
import secrets
import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, datetime

from remote_ai_cli.db import Database

logger = logging.getLogger(__name__)

STATUS_PENDING = "PENDING"
STATUS_APPROVED = "APPROVED"
STATUS_DENIED = "DENIED"
STATUS_TIMEOUT = "TIMEOUT"
STATUS_RESPONDING = "RESPONDING"
STATUS_RESPONSE_UNCONFIRMED = "RESPONSE_UNCONFIRMED"

# Without the characters that look alike (0/o, 1/l/i).
_ID_CHARS = "abcdefghjkmnpqrstuvwxyz23456789"
_ID_LENGTH = 6

_IS_EXPIRED = """created_at <= CASE
    WHEN provider_approval_id = '' THEN ?
    WHEN action = 'PROVIDER:claude' THEN ?
    ELSE ? END"""

_OutputSink = Callable[[str, str, str], None]


def _now() -> str:
    return datetime.now(UTC).isoformat()


class ApprovalManager:
    def __init__(
        self,
        db: Database,
        host_id: str,
        timeout_seconds: int = 600,
        on_event: _OutputSink | None = None,
        provider_timeout_seconds: float | None = None,
        claude_timeout_seconds: float | None = None,
    ) -> None:
        self.db = db
        self.host_id = host_id
        self.timeout_seconds = timeout_seconds
        # Mid-turn provider requests block a running turn: own, shorter limit.
        self.provider_timeout_seconds = provider_timeout_seconds or timeout_seconds
        self.claude_timeout_seconds = claude_timeout_seconds or self.provider_timeout_seconds
        self._on_event = on_event

    # --- SQLite CRUD ---------------------------------------------------------

    def create_request(
        self,
        session_id: str,
        command_id: str,
        action: str,
        detail: str,
        provider_approval_id: str = "",
    ) -> str:
        """Register a PENDING approval; returns approval_id.

        `provider_approval_id` links a command-level approval to a live
        provider (mid-turn) approval so a decision can be answered on both.
        """
        approval_id = self._new_id()
        self.db.execute(
            """INSERT INTO approvals
               (approval_id, created_at, host_id, session_id, command_id,
                action, detail, status, provider_approval_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                approval_id,
                _now(),
                self.host_id,
                session_id,
                command_id,
                action,
                detail[:4000],
                STATUS_PENDING,
                provider_approval_id,
            ),
        )
        return approval_id

    def _new_id(self) -> str:
        """Short: it is typed on a phone. It names a request, it is no secret."""
        while True:
            approval_id = "".join(secrets.choice(_ID_CHARS) for _ in range(_ID_LENGTH))
            if self.get(approval_id) is None:
                return approval_id

    def create_provider_request(
        self,
        session_id: str,
        provider: str,
        provider_approval_id: str,
        detail: str,
    ) -> str:
        """Register a provider-level (mid-turn) approval — B5.

        Codex asks mid-turn; nothing else created a row for it, so /ok /no
        had nothing to decide on. One row per provider request. Request ids
        restart with the app-server, hence the session in the lookup.
        """
        existing = self.db.one(
            """SELECT approval_id FROM approvals
               WHERE provider_approval_id = ? AND session_id = ? AND host_id = ?
                 AND status IN (?, ?)""",
            (provider_approval_id, session_id, self.host_id, STATUS_PENDING, STATUS_RESPONDING),
        )
        if existing is not None:
            return str(existing["approval_id"])
        return self.create_request(
            session_id=session_id,
            command_id="",
            action=f"PROVIDER:{provider}",
            detail=detail,
            provider_approval_id=provider_approval_id,
        )

    def get(self, approval_id: str) -> sqlite3.Row | None:
        return self.db.one("SELECT * FROM approvals WHERE approval_id = ?", (approval_id,))

    def pending_for_command(self, command_id: str) -> sqlite3.Row | None:
        return self.db.one(
            """SELECT * FROM approvals
               WHERE command_id = ? AND host_id = ? AND status = ?
               ORDER BY created_at LIMIT 1""",
            (command_id, self.host_id, STATUS_PENDING),
        )

    def pending_provider(
        self, session_id: str, provider_approval_id: str = ""
    ) -> list[sqlite3.Row]:
        """Unanswered mid-turn requests of one session (all, or one by id)."""
        return self.db.query(
            """SELECT * FROM approvals
               WHERE host_id = ? AND session_id = ? AND status = ?
                 AND provider_approval_id != '' AND command_id = ''
                 AND (? = '' OR provider_approval_id = ?)""",
            (
                self.host_id,
                session_id,
                STATUS_PENDING,
                provider_approval_id,
                provider_approval_id,
            ),
        )

    def decide(
        self,
        approval_id: str,
        decision: str,
        decided_by: str = "",
    ) -> str | None:
        """Apply a client decision to a pending approval.

        Returns the resulting status when a transition happened, else None.
        """
        status = decision.strip().upper()
        if status == "APPROVED":
            final = STATUS_APPROVED
        elif status in ("DENIED", "DENY", "REJECT", "REJECTED"):
            final = STATUS_DENIED
        else:
            logger.warning("Approval %s: unrecognized decision %r", approval_id, decision)
            return None
        return self._transition(approval_id, STATUS_PENDING, final, decided_by)

    def begin_decision(
        self, approval_id: str, decision: str, decided_by: str = ""
    ) -> sqlite3.Row | None:
        """Check the deadline and reserve a provider response in one update."""
        with self.db.transaction() as cursor:
            now = time.time()
            cursor.execute(
                f"""UPDATE approvals SET status = CASE
                           WHEN {_IS_EXPIRED} THEN ?
                           WHEN provider_approval_id != '' THEN ?
                           ELSE ? END,
                       decided_by = ?, decided_at = ?
                   WHERE approval_id = ? AND host_id = ? AND status = ?""",
                (
                    *self._cutoffs(now),
                    STATUS_TIMEOUT,
                    STATUS_RESPONDING,
                    decision,
                    decided_by,
                    datetime.fromtimestamp(now, tz=UTC).isoformat(),
                    approval_id,
                    self.host_id,
                    STATUS_PENDING,
                ),
            )
            if cursor.rowcount != 1:
                return None
            row: sqlite3.Row = cursor.execute(
                "SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)
            ).fetchone()
            return row

    def finish_response(self, approval_id: str, status: str, decided_by: str) -> str | None:
        """Finalize the one response reserved by begin_decision."""
        return self._transition(approval_id, STATUS_RESPONDING, status, decided_by)

    def _transition(
        self, approval_id: str, previous: str, status: str, decided_by: str
    ) -> str | None:
        cursor = self.db.execute(
            """UPDATE approvals SET status = ?, decided_by = ?, decided_at = ?
               WHERE approval_id = ? AND host_id = ? AND status = ?""",
            (status, decided_by, _now(), approval_id, self.host_id, previous),
        )
        return status if cursor.rowcount == 1 else None

    def _cutoffs(self, now: float) -> tuple[str, str, str]:
        return (
            datetime.fromtimestamp(now - self.timeout_seconds, tz=UTC).isoformat(),
            datetime.fromtimestamp(now - self.claude_timeout_seconds, tz=UTC).isoformat(),
            datetime.fromtimestamp(now - self.provider_timeout_seconds, tz=UTC).isoformat(),
        )

    def expire_timeouts(self, everything: bool = False) -> list[sqlite3.Row]:
        """Return the rows that expired. At boot also settle unfinished responses."""
        with self.db.transaction() as cursor:
            now = time.time()
            decided_at = datetime.fromtimestamp(now, tz=UTC).isoformat()
            rows = cursor.execute(
                f"""SELECT approval_id, status FROM approvals WHERE host_id = ? AND (
                       (status = ? AND (? OR {_IS_EXPIRED}))
                       OR (? AND status = ?)
                   )""",
                (
                    self.host_id,
                    STATUS_PENDING,
                    everything,
                    *self._cutoffs(now),
                    everything,
                    STATUS_RESPONDING,
                ),
            ).fetchall()
            expired = []
            for row in rows:
                status = (
                    STATUS_TIMEOUT
                    if row["status"] == STATUS_PENDING
                    else STATUS_RESPONSE_UNCONFIRMED
                )
                cursor.execute(
                    """UPDATE approvals SET status = ?, decided_at = ?
                       WHERE approval_id = ? AND status = ?""",
                    (status, decided_at, row["approval_id"], row["status"]),
                )
                if cursor.rowcount == 1:
                    expired.append(
                        cursor.execute(
                            "SELECT * FROM approvals WHERE approval_id = ?", (row["approval_id"],)
                        ).fetchone()
                    )
            return expired

    def audit(self, approval_id: str, text: str) -> None:
        """Human-readable audit line into the event stream."""
        if self._on_event is not None:
            row = self.get(approval_id)
            sid = row["session_id"] if row else ""
            self._on_event(sid, "system", text)
