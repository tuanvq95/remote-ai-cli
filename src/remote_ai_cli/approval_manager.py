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
        approval_id = f"apr-{uuid.uuid4()}"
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
                 AND status = ?""",
            (provider_approval_id, session_id, self.host_id, STATUS_PENDING),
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
        """Apply a machine-B decision to a pending approval.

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

    def expire_timeouts(self, everything: bool = False) -> list[sqlite3.Row]:
        """Mark PENDING approvals older than timeout as TIMEOUT. Returns them.
        `everything` ignores the age (boot: nothing is waiting anymore)."""
        now = time.time()
        cutoff = datetime.fromtimestamp(now - self.timeout_seconds, tz=UTC).isoformat()
        provider_cutoff = datetime.fromtimestamp(
            now - self.provider_timeout_seconds, tz=UTC
        ).isoformat()
        claude_cutoff = datetime.fromtimestamp(
            now - self.claude_timeout_seconds, tz=UTC
        ).isoformat()
        rows = self.db.query(
            """SELECT * FROM approvals
               WHERE host_id = ? AND status = ?
                 AND (? OR created_at < CASE
                        WHEN provider_approval_id = '' THEN ?
                        WHEN action = 'PROVIDER:claude' THEN ?
                        ELSE ? END)""",
            (self.host_id, STATUS_PENDING, everything, cutoff, claude_cutoff, provider_cutoff),
        )
        for row in rows:
            self.db.execute(
                """UPDATE approvals SET status = ?, decided_at = ?
                   WHERE approval_id = ?""",
                (STATUS_TIMEOUT, _now(), row["approval_id"]),
            )
        return rows

    def audit(self, approval_id: str, text: str) -> None:
        """Human-readable audit line into the event stream."""
        if self._on_event is not None:
            row = self.get(approval_id)
            sid = row["session_id"] if row else ""
            self._on_event(sid, "system", text)
