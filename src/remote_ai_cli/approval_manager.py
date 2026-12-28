"""Approval workflow (M11): approve/deny sensitive actions before they run.

Two approval surfaces:
1. Command-level: AgentCore can require approval for configured sensitive
   actions (APPROVE_ACTIONS) before dispatching. The command stays CLAIMED
   while its approval is PENDING; when machine B writes APPROVED/DENIED to
   the APPROVALS sheet, the agent re-checks and finishes or aborts.
2. Provider-level: Codex app-server asks for command/file-change approvals
   mid-turn (spike s6). Those flow through ProviderEvent(kind="approval_request")
   and are answered via SessionManager.approve / provider.resolve_approval.

Audit: every decision is written to the approvals table (SQLite truth) and
mirrored to the APPROVALS sheet, so machine B always sees history (M11
"có lịch sử người thực hiện thao tác").
"""

from __future__ import annotations

import logging
import sqlite3
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from remote_ai_cli.db import Database

logger = logging.getLogger(__name__)

STATUS_PENDING = "PENDING"
STATUS_APPROVED = "APPROVED"
STATUS_DENIED = "DENIED"
STATUS_TIMEOUT = "TIMEOUT"

# Commands that require approval before execution (sensitive action detection).
# Everything else runs immediately — whitelist gates already block unknown projects.
DEFAULT_SENSITIVE_ACTIONS: tuple[str, ...] = ()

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
    ) -> None:
        self.db = db
        self.host_id = host_id
        self.timeout_seconds = timeout_seconds
        self._on_event = on_event

    # --- SQLite CRUD ---------------------------------------------------------

    def create_request(
        self,
        session_id: str,
        command_id: str,
        action: str,
        detail: str,
    ) -> str:
        """Register a PENDING approval; returns approval_id."""
        approval_id = f"apr-{uuid.uuid4()}"
        self.db.execute(
            """INSERT INTO approvals
               (approval_id, created_at, host_id, session_id, command_id,
                action, detail, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                approval_id,
                _now(),
                self.host_id,
                session_id,
                command_id,
                action,
                detail[:4000],
                STATUS_PENDING,
            ),
        )
        return approval_id

    def get(self, approval_id: str) -> sqlite3.Row | None:
        return self.db.one("SELECT * FROM approvals WHERE approval_id = ?", (approval_id,))

    def pending_for_command(self, command_id: str) -> sqlite3.Row | None:
        return self.db.one(
            """SELECT * FROM approvals
               WHERE command_id = ? AND host_id = ? AND status = ?
               ORDER BY created_at LIMIT 1""",
            (command_id, self.host_id, STATUS_PENDING),
        )

    def decide_from_sheet(
        self,
        approval_id: str,
        decision: str,
        decided_by: str = "",
    ) -> str | None:
        """Apply a machine-B decision written to the APPROVALS sheet.

        Returns the resulting status when a transition happened, else None.
        """
        row = self.get(approval_id)
        if row is None:
            logger.warning("Approval %s unknown — ignoring decision", approval_id)
            return None
        if row["status"] != STATUS_PENDING:
            return None  # already decided; idempotent
        status = decision.strip().upper()
        if status == "APPROVED":
            final = STATUS_APPROVED
        elif status in ("DENIED", "DENY", "REJECT", "REJECTED"):
            final = STATUS_DENIED
        else:
            logger.warning("Approval %s: unrecognized decision %r", approval_id, decision)
            return None
        self.db.execute(
            """UPDATE approvals SET status = ?, decided_by = ?, decided_at = ?
               WHERE approval_id = ?""",
            (final, decided_by, _now(), approval_id),
        )
        return final

    def expire_timeouts(self) -> list[sqlite3.Row]:
        """Mark PENDING approvals older than timeout as TIMEOUT. Returns them."""
        cutoff = datetime.fromtimestamp(time.time() - self.timeout_seconds, tz=UTC).isoformat()
        rows = self.db.query(
            """SELECT * FROM approvals
               WHERE host_id = ? AND status = ? AND created_at < ?""",
            (self.host_id, STATUS_PENDING, cutoff),
        )
        for row in rows:
            self.db.execute(
                """UPDATE approvals SET status = ?, decided_at = ?
                   WHERE approval_id = ?""",
                (STATUS_TIMEOUT, _now(), row["approval_id"]),
            )
        return rows

    def audit(self, approval_id: str, text: str) -> None:
        """Human-readable audit line into the event stream (visible in Sidebar)."""
        if self._on_event is not None:
            row = self.get(approval_id)
            sid = row["session_id"] if row else ""
            self._on_event(sid, "system", text)
