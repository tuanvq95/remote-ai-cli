"""Agent Core (M04 + M06/M08): orchestration loop over SQLite + transport.

Pipeline per command:
  transport.fetch_commands -> upsert into SQLite (idempotent by command_id)
  -> claim in SQLite (single winner) -> mirror CLAIMED
  -> validate (project whitelist) -> dispatch to SessionManager
  -> DONE/FAILED both stores

Approval gating (M11, S1-4) is non-blocking: a sensitive command parks in
WAITING_APPROVAL and the loop keeps polling, heartbeating and flushing.
Decisions arrive as APPROVE/DENY commands or sheet-level polls; on the next
tick the parked command is resumed, failed, or re-parked.

Recovery invariants:
- Boot resets stale CLAIMED commands (crash mid-run) and parked
  WAITING_APPROVAL commands to FAILED so prompts never silently re-run.
- Output events go to the events table first (synced=0), then flush.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from remote_ai_cli.ansi import strip_ansi
from remote_ai_cli.approval_manager import (
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_PENDING,
    ApprovalManager,
)
from remote_ai_cli.config import AppConfig
from remote_ai_cli.db import Database
from remote_ai_cli.repositories import (
    STATUS_CLAIMED,
    STATUS_DONE,
    STATUS_FAILED,
    CommandRepository,
    EventRepository,
    SessionRepository,
)
from remote_ai_cli.session_manager import SessionError, SessionManager
from remote_ai_cli.transport import Transport

logger = logging.getLogger(__name__)

# Internal command status: parked on a pending approval (claimed, not run yet).
STATUS_WAITING_APPROVAL = "WAITING_APPROVAL"

_OutputSink = Callable[[str, str, str], None]


class AgentCore:
    def __init__(
        self,
        cfg: AppConfig,
        transport: Transport,
        db: Database,
    ) -> None:
        self.cfg = cfg
        self.transport = transport
        self.db = db
        self.cmd_repo = CommandRepository(db)
        self.event_repo = EventRepository(db)
        self.session_repo = SessionRepository(db)
        self.approvals = ApprovalManager(
            db,
            host_id=cfg.host.id,
            timeout_seconds=cfg.agent.approval_timeout_seconds,
            on_event=self.emit_event,
            provider_timeout_seconds=cfg.agent.codex.approval_timeout_seconds,
        )
        # Guards command completion against turn results from reader threads.
        self._turn_lock = threading.Lock()
        self._ended_turns: set[str] = set()
        # Last session state sent to the sheet, to mirror only changes.
        self._mirrored: dict[str, tuple[str, ...]] = {}
        self._stop = False
        # Last time any session activity happened (adaptive polling, S3-3).
        self._last_activity: float = time.monotonic()
        # Injectable sink for unit tests; production mirrors via transport.
        self._sink: _OutputSink | None = None
        # Session manager (M08) — injected so tests can use a fake provider.
        self.manager: SessionManager | None = None
        # Last retention-purge timestamp; -inf so the first flush may purge.
        self._last_purge: float = float("-inf")

    # --- lifecycle -----------------------------------------------------------

    def run(self) -> None:
        self._reconcile_boot()
        if self.manager is not None:
            self.manager.reconcile_boot()
        self.register_host()
        logger.info("AgentCore running: host=%s", self.cfg.host.id)

        last_poll = 0.0
        last_flush = 0.0
        last_heartbeat = 0.0
        last_approval = 0.0
        while not self._stop:
            now = time.monotonic()
            poll_interval = self._current_poll_interval()
            if now - last_poll >= poll_interval:
                self.poll_once()
                last_poll = now
            if now - last_flush >= self.cfg.polling.output_flush_interval_seconds:
                self.flush_output_once()
                self._flush_transport()
                last_flush = now
            if now - last_heartbeat >= self.cfg.host.heartbeat_interval_seconds:
                self.heartbeat()
                last_heartbeat = now
            if now - last_approval >= self.cfg.agent.approval_poll_interval_seconds:
                self.resume_pending_approvals()
                self.poll_approval_sheet()
                last_approval = now
            time.sleep(1.0)

    def _current_poll_interval(self) -> float:
        """S3-3 adaptive polling (main.md §4): fast while a session is busy,
        slower when idle, slowest after a long quiet period."""
        cfg = self.cfg.polling
        manager = self.manager
        if manager is None:
            return float(cfg.command_interval_seconds)
        busy = any(
            handle.status.value in ("RUNNING", "PENDING_APPROVAL")
            for handle in getattr(manager, "_handles", {}).values()
        )
        if busy:
            return float(cfg.busy_interval_seconds)
        idle_for = time.monotonic() - self._last_activity
        if idle_for >= cfg.deep_idle_after_seconds:
            return float(cfg.deep_idle_interval_seconds)
        return float(cfg.idle_interval_seconds)

    def stop(self) -> None:
        self._stop = True
        if self.manager is not None:
            try:
                self.manager.close_all()
            except Exception as exc:
                logger.warning("Closing sessions on shutdown failed: %s", exc)
        # M12 worker health: stop the codex app-server process too.
        for provider in getattr(self.manager, "providers", {}).values():
            server = getattr(provider, "_server", None)
            if server is not None:
                try:
                    server.stop()
                except Exception as exc:
                    logger.debug("Stopping provider server failed: %s", exc)

    # --- boot recovery -------------------------------------------------------

    def _reconcile_boot(self) -> None:
        """Crashed mid-run claims must not silently re-execute (M12)."""
        for status in (STATUS_CLAIMED, STATUS_WAITING_APPROVAL):
            rows = self.db.query(
                "SELECT command_id, sheet_row FROM commands WHERE status = ?", (status,)
            )
            for row in rows:
                logger.warning(
                    "Recovering stale %s command %s -> FAILED", status, row["command_id"]
                )
                self.cmd_repo.finish(
                    row["command_id"], STATUS_FAILED, error="agent restarted mid-run"
                )
                self.transport.mark_finished(
                    row["sheet_row"], STATUS_FAILED, error="agent restarted mid-run"
                )
        # M11: approvals still PENDING at boot will never be answered in time —
        # expire them so the UI does not show ghosts.
        timed_out = self.approvals.expire_timeouts()
        for row in timed_out:
            self.transport.mirror_approval_decided(
                row["approval_id"], "TIMEOUT", str(row["decided_by"] or "")
            )

    # --- command loop ----------------------------------------------------------

    def poll_once(self) -> int:
        """One poll cycle. Returns number of commands executed."""
        try:
            remote_cmds = self.transport.fetch_commands()
        except Exception as exc:
            logger.warning("Command poll failed: %s", exc)
            return 0

        executed = 0
        for rcmd in remote_cmds:
            is_new = self.cmd_repo.upsert_from_sheet(
                rcmd.command_id,
                rcmd.created_at,
                rcmd.host_id,
                rcmd.session_id,
                rcmd.action,
                rcmd.payload,
                sheet_row=rcmd.ref,
            )
            if not is_new:
                # Already known locally; remote status may lag. Skip re-execution.
                logger.debug("Command %s already in local DB — skipping", rcmd.command_id)
                self._remirror(rcmd.command_id)
                continue
            self._last_activity = time.monotonic()
            if self.execute_command(rcmd.command_id):
                executed += 1
        self._flush_transport()
        return executed

    def _remirror(self, command_id: str) -> None:
        """Still offered as pending: the sheet missed our status update."""
        row = self.db.one("SELECT * FROM commands WHERE command_id = ?", (command_id,))
        if row is None or row["status"] not in (STATUS_DONE, STATUS_FAILED):
            return
        running = self.manager is not None and self.manager.is_pending(command_id)
        status = "RUNNING" if running else row["status"]
        self.transport.mark_finished(row["sheet_row"], status, error=row["error"] or "")

    def _mirror_sessions(self) -> None:
        """Queue every session whose state changed since it was last sent."""
        keys = ("project_id", "provider", "title", "status", "mode", "provider_session_id")
        rows = self.db.query("SELECT * FROM sessions WHERE host_id = ?", (self.cfg.host.id,))
        for row in rows:
            state = tuple(str(row[k] or "") for k in keys)
            session_id = str(row["session_id"])
            if self._mirrored.get(session_id) == state:
                continue
            self.transport.mirror_session(
                session_id, {"session_id": session_id, **dict(zip(keys, state, strict=True))}
            )
            self._mirrored[session_id] = state

    def _flush_transport(self) -> None:
        """Push accumulated mirrors when the transport supports it (S3)."""
        self._mirror_sessions()
        flush = getattr(self.transport, "flush_pending", None)
        if callable(flush):
            try:
                flush()
            except Exception as exc:
                logger.debug("Transport mirror flush failed: %s", exc)

    def execute_command(self, command_id: str) -> bool:
        """Claim from SQLite, validate, execute, finish. Returns True if executed."""
        if not self.cmd_repo.claim(command_id, self.cfg.host.id):
            logger.info("Command %s not claimable locally — skipping", command_id)
            return False
        self._last_activity = time.monotonic()

        row = self.db.one("SELECT * FROM commands WHERE command_id = ?", (command_id,))
        if row is None:
            return False
        sheet_row = row["sheet_row"]
        self.transport.mark_claimed(sheet_row)

        try:
            self._validate(row)
            approval_id = self._maybe_require_approval(row)
            if approval_id is not None:
                # Parked, not executed: WAITING_APPROVAL, loop keeps running.
                self._park(command_id, approval_id)
                return False
            self._execute(row)
            self._complete(row)
            return True
        except Exception as exc:
            logger.exception("Command %s failed", command_id)
            self.cmd_repo.finish(command_id, STATUS_FAILED, error=str(exc))
            self.transport.mark_finished(sheet_row, STATUS_FAILED, error=str(exc))
            return False

    def _complete(self, row: sqlite3.Row) -> None:
        """Record a successful dispatch. A prompt stays RUNNING on the sheet
        until its turn ends; SQLite says DONE so it can never run again."""
        command_id = row["command_id"]
        with self._turn_lock:
            if command_id in self._ended_turns:
                return  # the turn already finished and reported
            self.cmd_repo.finish(command_id, STATUS_DONE)
            running = self.manager is not None and self.manager.is_pending(command_id)
            self.transport.mark_finished(row["sheet_row"], "RUNNING" if running else STATUS_DONE)

    def finish_turn(self, session_id: str, command_id: str, error: str = "") -> None:
        """SessionManager callback: the reply to one prompt is complete."""
        status = STATUS_FAILED if error else STATUS_DONE
        with self._turn_lock:
            self._ended_turns.add(command_id)
            row = self.db.one("SELECT sheet_row FROM commands WHERE command_id = ?", (command_id,))
            if row is None:
                return
            self.cmd_repo.finish(command_id, status, error=error)
            self.transport.mark_finished(row["sheet_row"], status, error=error[:4000])

    def reply(self, row: sqlite3.Row, text: str) -> None:
        """Answer one command in its "Trả lời" cell."""
        self.emit_event(row["session_id"], "reply", text, command_id=row["command_id"])

    def _park(self, command_id: str, approval_id: str) -> None:
        """Park a sensitive command on its pending approval (S1-4)."""
        self.db.execute(
            """UPDATE commands SET status = ?, waiting_approval = ?
               WHERE command_id = ?""",
            (STATUS_WAITING_APPROVAL, approval_id, command_id),
        )

    def _maybe_require_approval(self, row: sqlite3.Row) -> str | None:
        """M11 sensitive-action gate (non-blocking, S1-4).

        Returns the approval_id to wait on, or None when no approval is needed.
        The command is parked by the caller; `resume_pending_approvals` picks
        it up once the approval is decided.

        Idempotency guard: an earlier attempt may have been interrupted after
        creating the approval row but before parking (or after parking but
        before the sheet status caught up). Reuse the pending approval instead
        of stacking duplicates.
        """
        action = _effective_action(row)
        sensitive = {a.upper() for a in self.cfg.agent.approve_actions}
        if "CLOSE_SESSION" in sensitive:
            sensitive.add("TERMINATE")
        if action not in sensitive:
            return None
        existing = self.approvals.pending_for_command(row["command_id"])
        if existing is not None:
            approval_id = str(existing["approval_id"])
        else:
            # A previous attempt already created one (boot recovery leaves the
            # command CLAIMED, and it is retried by whoever re-polls it):
            # reuse, never stack a second approval for the same command.
            prior = self.db.one(
                """SELECT approval_id FROM approvals
                   WHERE command_id = ? ORDER BY created_at DESC LIMIT 1""",
                (row["command_id"],),
            )
            if prior is not None:
                approval_id = prior["approval_id"]
                self.emit_event(
                    row["session_id"],
                    "system",
                    f"[approval] reusing existing approval {approval_id} for {action}",
                )
            else:
                approval_id = self.approvals.create_request(
                    session_id=row["session_id"],
                    command_id=row["command_id"],
                    action=action,
                    detail=f"Command {row['command_id']} ({action}) requires approval",
                )
                approval_row = self.approvals.get(approval_id)
                self.transport.mirror_approval_new(dict(approval_row) if approval_row else {})
                self.reply(
                    row,
                    f"[chờ duyệt] {action} — gõ /ok hoặc /no "
                    f"(hết hạn sau {self.cfg.agent.approval_timeout_seconds}s)",
                )
        return approval_id
