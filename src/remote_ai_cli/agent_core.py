"""Agent Core (M04 + M06/M08): orchestration loop over SQLite + transport.

Pipeline per command:
  transport.fetch_commands -> upsert into SQLite (idempotent by command_id)
  -> claim in SQLite (single winner) -> mirror CLAIMED
  -> validate (project whitelist) -> dispatch to SessionManager
  -> DONE/FAILED both stores

Approval gating (M11, S1-4) is non-blocking: a sensitive command parks in
WAITING_APPROVAL and the loop keeps polling, heartbeating and flushing.
Decisions arrive as /ok and /no commands; on the next
tick the parked command is resumed, failed, or re-parked.

Recovery invariants:
- Commands older than command_ttl_seconds are refused, never run late.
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
    STATUS_RESPONDING,
    STATUS_RESPONSE_UNCONFIRMED,
    STATUS_TIMEOUT,
    ApprovalManager,
)
from remote_ai_cli.claude_limits import Limit
from remote_ai_cli.config import AppConfig
from remote_ai_cli.db import Database
from remote_ai_cli.repositories import (
    STATUS_CLAIMED,
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_RUNNING,
    CommandRepository,
    EventRepository,
    SessionRepository,
    is_local,
)
from remote_ai_cli.session_manager import SessionError, SessionManager
from remote_ai_cli.transport import Transport

logger = logging.getLogger(__name__)

# Internal command status: parked on a pending approval (claimed, not run yet).
STATUS_WAITING_APPROVAL = "WAITING_APPROVAL"

# What the manager window reads to tell how the agent is doing (schema_meta).
META_READY = "agent_ready"  # when the running agent connected; empty before that
META_LAST_SYNC = "last_sync"  # last answer from the Web App

LIMITS_SECONDS = 300.0  # each reading starts the Claude CLI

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
            claude_timeout_seconds=cfg.agent.claude.approval_timeout_seconds,
        )
        # Guards command completion against turn results from reader threads.
        self._turn_lock = threading.Lock()
        self._ended_turns: set[str] = set()
        # Last session state sent to the sheet, to mirror only changes.
        self._mirrored: dict[str, tuple[str, ...]] = {}
        self._recover_approval_mirrors = True
        self._stop = False
        # Last time any session activity happened (adaptive polling, S3-3).
        self._last_activity: float = time.monotonic()
        # Injectable sink for unit tests; production mirrors via transport.
        self._sink: _OutputSink | None = None
        # Session manager (M08) — injected so tests can use a fake provider.
        self.manager: SessionManager | None = None
        # Reads how much of the Claude plan is used; None when Claude is not in use.
        self.ask_limits: Callable[[], list[Limit]] | None = None
        self._limits_thread: threading.Thread | None = None
        # Last retention-purge timestamp; -inf so the first flush may purge.
        self._last_purge: float = float("-inf")

    # --- lifecycle -----------------------------------------------------------

    def run(self) -> None:
        self._reconcile_boot()
        if self.manager is not None:
            self.manager.reconcile_boot()
        self.mirror_projects()
        self.heartbeat()
        self.db.set_meta(META_READY, datetime.now(UTC).isoformat())
        logger.info("AgentCore running: host=%s", self.cfg.host.id)

        last_poll = 0.0
        last_flush = 0.0
        last_heartbeat = 0.0
        last_approval = 0.0
        last_limits = float("-inf")
        while not self._stop:
            self.run_local_commands()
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
            if now - last_limits >= LIMITS_SECONDS:
                self.read_limits()
                last_limits = now
            if now - last_approval >= self.cfg.agent.approval_poll_interval_seconds:
                self.resume_pending_approvals()
                self.expire_approvals()
                last_approval = now
            time.sleep(1.0)

    def _current_poll_interval(self) -> float:
        """S3-3 adaptive polling (main.md §4): fast while a session is busy,
        slower when idle, slowest after a long quiet period."""
        cfg = self.cfg.polling
        busy = any(
            handle.status.value in ("RUNNING", "PENDING_APPROVAL")
            for handle in getattr(self.manager, "_handles", {}).values()
        )
        if busy:
            return float(cfg.busy_interval_seconds)
        idle_for = time.monotonic() - self._last_activity
        if idle_for >= cfg.deep_idle_after_seconds:
            return float(cfg.deep_idle_interval_seconds)
        return float(cfg.idle_interval_seconds)

    def stop(self) -> None:
        """Ask the loop to end. Called from a signal handler, so it takes no
        lock: the main thread may be holding one right now."""
        self._stop = True

    def shutdown(self) -> None:
        """Close every provider process, after the loop has ended."""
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
        """Crashed mid-run claims must not silently re-execute (M12). Commands
        saved but never claimed are still PENDING: the next poll runs them."""
        for status, reason in (
            (STATUS_CLAIMED, "agent restarted mid-run"),
            (STATUS_WAITING_APPROVAL, "agent restarted mid-run"),
            (STATUS_RUNNING, "Lượt chạy bị ngắt"),
        ):
            rows = self.db.query("SELECT command_id FROM commands WHERE status = ?", (status,))
            for row in rows:
                logger.warning(
                    "Recovering stale %s command %s -> FAILED", status, row["command_id"]
                )
                self.cmd_repo.finish(row["command_id"], STATUS_FAILED, error=reason)
        for row in self.cmd_repo.pending_local():
            # Whoever clicked has been told that the agent was off.
            self.cmd_repo.cancel(row["command_id"], "Agent khởi động lại trước khi thực hiện")
        # Reports wait in memory, so the last ones may have died with the old
        # process. The sheet ignores those it already has.
        for row in self.cmd_repo.recently_finished():
            self.transport.mark_finished(row["sheet_row"], row["status"], error=row["error"] or "")
        # M11: whatever was waiting for these approvals died with the old
        # process — expire them so the UI does not show ghosts.
        for row in self.approvals.expire_timeouts(everything=True):
            self.transport.mirror_approval_decided(
                row["approval_id"], row["status"], str(row["decided_by"] or "")
            )

    def mirror_projects(self) -> None:
        """Queue the whitelist for the sheet's picker. It only changes on restart."""
        rows = self.db.query(
            "SELECT project_id, name FROM projects WHERE allowed = 1 AND host_id = ? "
            "ORDER BY project_id",
            (self.cfg.host.id,),
        )
        self.transport.mirror_projects(
            [{"project_id": str(r["project_id"]), "name": str(r["name"] or "")} for r in rows]
        )

    # --- command loop ----------------------------------------------------------

    def run_local_commands(self) -> int:
        """Commands of the manager window. They wait in SQLite, so no port is open."""
        rows = self.cmd_repo.pending_local()
        for row in rows:
            self.execute_command(row["command_id"])
        if rows:
            self._flush_transport()
        return len(rows)

    def poll_once(self) -> int:
        """One poll cycle. Returns number of commands executed."""
        try:
            remote_cmds = self.transport.fetch_commands()
        except Exception as exc:
            logger.warning("Command poll failed: %s", exc)
            return 0
        self.db.set_meta(META_LAST_SYNC, datetime.now(UTC).isoformat())

        if self._recover_approval_mirrors:
            self._restore_approval_mirrors()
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
            if not is_new and not self.cmd_repo.is_unclaimed(rcmd.command_id):
                # Already known locally; remote status may lag. Skip re-execution.
                logger.debug("Command %s already in local DB — skipping", rcmd.command_id)
                self._remirror(rcmd.command_id)
                continue
            self._last_activity = time.monotonic()
            ttl = self.cfg.agent.command_ttl_seconds
            if rcmd.age_seconds > ttl:
                reason = f"Lệnh quá hạn (chờ hơn {ttl} giây) — gõ lại nếu vẫn cần"
                self.cmd_repo.finish(rcmd.command_id, STATUS_FAILED, error=reason)
                self.transport.mark_finished(rcmd.ref, STATUS_FAILED, error=reason)
                continue
            if self.execute_command(rcmd.command_id):
                executed += 1
        self._flush_transport()
        return executed

    def _restore_approval_mirrors(self) -> None:
        """Resend terminal decisions the Sheet missed before the agent restarted."""
        pending_ids = self.transport.pending_approval_ids
        if pending_ids is None:
            return
        for approval_id in pending_ids:
            row = self.approvals.get(approval_id)
            if row is None or row["host_id"] != self.cfg.host.id:
                continue
            if row["status"] not in (STATUS_PENDING, STATUS_RESPONDING):
                self.transport.mirror_approval_decided(
                    approval_id, row["status"], str(row["decided_by"] or "")
                )
        self._recover_approval_mirrors = False

    def _remirror(self, command_id: str) -> None:
        """Still offered as pending: the sheet missed our status update."""
        row = self.db.one("SELECT * FROM commands WHERE command_id = ?", (command_id,))
        if row is None or row["status"] not in (STATUS_RUNNING, STATUS_DONE, STATUS_FAILED):
            return
        self.transport.mark_finished(row["sheet_row"], row["status"], error=row["error"] or "")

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
        """Push accumulated mirrors, each after the output that came before it."""
        self._mirror_sessions()
        self.transport.flush_pending(self._flush_all_output)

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
        """Record a successful dispatch. A prompt stays RUNNING until its turn
        ends; only PENDING commands can be claimed, so it never runs again."""
        command_id = row["command_id"]
        with self._turn_lock:
            if command_id in self._ended_turns:
                return  # the turn already finished and reported
            if self.manager is not None and self.manager.is_pending(command_id):
                self.cmd_repo.mark_running(command_id)
                self.transport.mark_finished(row["sheet_row"], STATUS_RUNNING)
            else:
                self.cmd_repo.finish(command_id, STATUS_DONE)
                self.transport.mark_finished(row["sheet_row"], STATUS_DONE)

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
        if is_local(row):
            return  # has no cell; the manager window reads its status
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
        if is_local(row):
            return None  # given at the AI Server itself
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
                    f"[chờ duyệt] {action} — trên Sheet: gõ /ok <mã> hoặc /no <mã>, mã ở dòng 3 "
                    f"(hết hạn sau {self.cfg.agent.approval_timeout_seconds}s)",
                )
        return approval_id

    def resume_pending_approvals(self) -> int:
        """S1-4: tick the parked commands; resume the approved, fail the rest.

        Runs from the main loop (and after decision commands) so a pending
        approval never blocks polling, heartbeats or output flushes.
        Returns number of commands finished (resumed or failed).
        """
        rows = self.db.query("SELECT * FROM commands WHERE status = ?", (STATUS_WAITING_APPROVAL,))
        finished = 0
        for row in rows:
            approval_id = row["waiting_approval"] or ""
            approval = self.approvals.get(approval_id) if approval_id else None
            status = approval["status"] if approval else STATUS_PENDING
            if status == STATUS_APPROVED:
                try:
                    self._execute(row)
                    self._complete(row)
                    finished += 1
                except Exception as exc:
                    logger.exception("Resumed command %s failed", row["command_id"])
                    self.cmd_repo.finish(row["command_id"], STATUS_FAILED, error=str(exc))
                    self.transport.mark_finished(row["sheet_row"], STATUS_FAILED, error=str(exc))
                    finished += 1
            elif status in (STATUS_DENIED, STATUS_TIMEOUT, STATUS_RESPONSE_UNCONFIRMED):
                # A TIMEOUT approval is never "executed": the decision may have
                # arrived after the deadline; re-deciding an expired approval
                # is impossible, so the command fails cleanly (E2E-16).
                reason = f"Approval {approval_id} {status} — command not executed (E2E-16)"
                self.cmd_repo.finish(row["command_id"], STATUS_FAILED, error=reason)
                self.transport.mark_finished(row["sheet_row"], STATUS_FAILED, error=reason)
                finished += 1
            # No final decision: leave parked, next tick re-checks.
        return finished

    def expire_approvals(self) -> None:
        """Time out unanswered approvals."""
        for row in self.approvals.expire_timeouts():
            self._expire_approval(row)

    def _expire_approval(self, row: sqlite3.Row) -> None:
        self._publish_approval_decision(
            row["approval_id"], STATUS_TIMEOUT, str(row["decided_by"] or "")
        )
        if row["provider_approval_id"] and self.manager is not None:
            try:
                self.manager.approve(row["session_id"], row["provider_approval_id"], "deny")
            except Exception as exc:
                logger.warning("Auto-deny of %s failed: %s", row["approval_id"], exc)
                message = "[hết hạn duyệt] không xác nhận được phản hồi từ chối tới CLI"
            else:
                message = "[hết hạn duyệt] đã tự từ chối"
            self.emit_event(row["session_id"], "reply", message)

    # --- validation / dispatch ---------------------------------------------------

    def _validate(self, row: sqlite3.Row) -> None:
        """Security gate (early M11): project whitelist before any execution."""
        action = row["action"].upper()

        if action in ("CONTROL", "ADOPT_SESSION"):
            # Project checks happen where a process is started (create/resume).
            return

        if action == "CREATE_SESSION":
            # New session: the project arrives in the payload, whitelist here.
            project_id = str(_parse_payload(row["payload"]).get("project_id", ""))
            if not self.session_repo.is_project_allowed(project_id):
                raise PermissionError(f"Project {project_id} not whitelisted (E2E-15)")
            return

        if action in ("APPROVE", "DENY"):
            # Approval decisions target approval rows; the approval_id in the
            # payload is itself the authorization check (decide
            # rejects unknown/already-decided approvals).
            return

        session_id = row["session_id"]
        if not session_id:
            return  # host-level commands have no project
        sess = self.session_repo.get(session_id)
        if sess is None:
            raise ValueError(f"Unknown session {session_id}")
        if not self.session_repo.is_project_allowed(sess["project_id"]):
            raise PermissionError(f"Project {sess['project_id']} not whitelisted (E2E-15)")

    def _execute(self, row: sqlite3.Row) -> None:
        """Dispatch one command to the Session Manager (Sprint 4 / M08)."""
        action = row["action"].upper()
        payload: dict[str, Any] = _parse_payload(row["payload"])
        # Re-read: parking may have taken a while; payload-level
        # session_id overrides are also applied here.
        fresh = self.db.one("SELECT * FROM commands WHERE command_id = ?", (row["command_id"],))
        if fresh is not None:
            row = fresh
        session_id = row["session_id"]

        if action == "PING":
            self.emit_event(session_id, "system", "[agent] pong")
            return

        if action in ("APPROVE", "DENY"):
            self._handle_approval_decision(action, payload)
            self.resume_pending_approvals()
            return

        if action == "CONTROL":
            self._handle_control(row, payload)
            return

        if action == "UNKNOWN_COMMAND":
            raise SessionError(
                f"Lệnh không hợp lệ: {payload.get('text', '')!r}. Gõ /help để xem lệnh."
            )

        manager = self.manager
        if manager is None:
            raise RuntimeError("SessionManager not configured — cannot run " + action)

        try:
            if action == "CREATE_SESSION":
                self._handle_create_session(manager, payload)
            elif action == "ADOPT_SESSION":
                if not is_local(row):
                    raise SessionError("Chỉ mở được session có sẵn từ cửa sổ quản lý")
                manager.adopt(
                    project_id=str(payload.get("project_id", "")),
                    provider=str(payload.get("provider", "")),
                    provider_session_id=str(payload.get("provider_session_id", "")),
                    title=str(payload.get("title", "")),
                )
            elif action == "SEND_PROMPT":
                self._require_session(session_id)
                manager.send_prompt(
                    session_id, str(payload.get("prompt", "")), ref=row["command_id"]
                )
            elif action == "INTERRUPT":
                self._require_session(session_id)
                manager.interrupt(session_id)
            elif action in ("TERMINATE", "CLOSE_SESSION"):
                if not session_id:
                    raise SessionError("TERMINATE/CLOSE_SESSION requires a session_id")
                manager.terminate(session_id)
            else:
                raise SessionError(f"Unknown action {action!r}")
        except SessionError:
            raise
        except Exception as exc:
            raise RuntimeError(f"{action} failed: {exc}") from exc

    # --- typed control commands (S3-4/S3-5) -----------------------------------------

    def _handle_control(self, row: sqlite3.Row, payload: dict[str, Any]) -> None:
        """Dispatch a typed "/..." command. The row already carries the session
        that was open on the client when the line was typed."""
        name = str(payload.get("name", "")).lower()
        session_id = str(row["session_id"] or "")

        if name == "/help":
            self.reply(
                row,
                "Lệnh: /new <dự án> <claude|codex> [tên] · /open <số> · /status · /stop · "
                "/end · /delete · /resume · /mode <chế độ> · /clear · /compact · /context · "
                "/model [tên] · /ok <mã> · /no <mã> · /projects",
            )
            return

        if name == "/projects":
            projects = self.db.query(
                "SELECT project_id, name FROM projects WHERE allowed = 1 ORDER BY project_id"
            )
            listing = "\n".join(f"{p['project_id']} ({p['name']})" for p in projects)
            self.reply(row, listing or "(trống) — khai báo trong config.yaml")
            return

        manager = self.manager
        if manager is None:
            raise RuntimeError("SessionManager not configured — cannot run " + name)

        if name == "/new":
            args = payload.get("args") or []
            if len(args) < 2:
                raise SessionError("Cú pháp: /new <dự án> <claude|codex> [tên]")
            self._handle_create_session(
                manager,
                {
                    "project_id": payload.get("project_id", ""),
                    "provider": payload.get("provider", "claude"),
                    "title": payload.get("title", ""),
                    "session_id": session_id,
                },
                row,
            )
            return

        if not session_id:
            raise SessionError("Chưa mở session — dùng /new hoặc /open <số>")

        if name == "/status":
            info = manager.status(session_id)
            self.reply(
                row,
                f"{info['title'] or session_id[:8]} · {info['project_id']} · {info['provider']} · "
                f"{info['status']} · chế độ {info['mode'] or 'mặc định'}"
                + manager.usage(session_id),
            )
        elif name == "/stop":
            manager.interrupt(session_id)
            self.reply(row, "Đã gửi yêu cầu ngắt")
        elif name == "/end":
            manager.terminate(session_id)
            self.reply(row, "Đã đóng session")
        elif name == "/delete":
            manager.delete(session_id)  # no reply: its cell goes too
        elif name == "/resume":
            resumed = manager.resume(session_id)
            self.reply(row, "Đã mở lại session" if resumed else "Session đang chạy rồi")
        elif name == "/mode":
            mode = str(payload.get("mode", ""))
            manager.set_mode(session_id, mode)
            self.reply(row, f"Đã đổi chế độ: {mode}")
        elif name == "/clear":
            manager.clear(session_id)
            self.reply(row, "Đã xóa ngữ cảnh, bắt đầu hội thoại mới")
        elif name in ("/compact", "/context", "/model"):
            # A turn of its own: the provider's answer lands on this command.
            text = " ".join([name, *[str(a) for a in payload.get("args") or []]])
            manager.send_prompt(session_id, text, ref=row["command_id"])
        elif name in ("/ok", "/no"):
            action = "APPROVE" if name == "/ok" else "DENY"
            approval_id = str(payload.get("approval_id") or "")
            self._check_approval(session_id, approval_id)
            self._handle_approval_decision(action, {"approval_id": approval_id})
            self.reply(row, "Đã đồng ý" if name == "/ok" else "Đã từ chối")
        else:
            raise SessionError(f"Lệnh không hỗ trợ: {name}")
        self.resume_pending_approvals()

    def _check_approval(self, session_id: str, approval_id: str) -> None:
        """/ok and /no answer the request the client was shown, and no other."""
        row = self.approvals.get(approval_id)
        if (
            row is None
            or row["status"] != STATUS_PENDING
            or row["host_id"] != self.cfg.host.id
            or row["session_id"] not in (session_id, "")
        ):
            raise SessionError("Yêu cầu đã được trả lời hoặc đã hết hiệu lực")

    def record_provider_approval(self, session_id: str, provider: str, event: Any) -> None:
        """B5/S4-2: a provider mid-turn approval request gets an approvals row.

        Wired into SessionManager via attach_approval_recorder(); the row is
        what /ok and /no operate on.
        """
        approval_id = self.approvals.create_provider_request(
            session_id=session_id,
            provider=provider,
            provider_approval_id=str(getattr(event, "approval_id", "") or ""),
            detail=str(getattr(event, "text", "") or "")[:4000],
        )
        row = self.approvals.get(approval_id)
        if row is not None and row["status"] == STATUS_PENDING:
            self.transport.mirror_approval_new(dict(row))

    def void_provider_approvals(self, session_id: str, provider_approval_id: str = "") -> None:
        """Close requests nobody can answer any more, so the sheet stops asking."""
        for row in self.approvals.pending_provider(session_id, provider_approval_id):
            final = self.approvals.decide(row["approval_id"], STATUS_DENIED, decided_by="agent")
            if final is not None:
                self.transport.mirror_approval_decided(row["approval_id"], final, "agent")

    def _handle_create_session(
        self, manager: SessionManager, payload: dict[str, Any], row: sqlite3.Row | None = None
    ) -> None:
        provider = str(payload.get("provider", "claude"))
        session_id = manager.create(
            project_id=str(payload.get("project_id", "")),
            provider=provider,
            title=str(payload.get("title", "")),
            payload=payload,
        )
        text = f"Đã tạo session {provider} ({session_id[:8]})"
        if row is None or is_local(row):
            self.emit_event(session_id, "system", text)
        else:
            self.emit_event(session_id, "reply", text, command_id=row["command_id"])

    def _require_session(self, session_id: str) -> None:
        if not session_id:
            raise SessionError("This action requires a session_id")

    # --- approval workflow (M11) ------------------------------------------------

    def _handle_approval_decision(self, action: str, payload: dict[str, Any]) -> None:
        """APPROVE/DENY command from the client: decide a pending approval.

        One row covers both surfaces (S4/B5): when the approvals row carries a
        provider_approval_id, the decision is answered on the provider too;
        command-level rows just flip and the waiting loop picks them up.
        """
        approval_id = str(payload.get("approval_id", ""))
        if not approval_id:
            raise SessionError("APPROVE/DENY requires payload.approval_id")
        decided_by = str(payload.get("decided_by", ""))
        decision = STATUS_APPROVED if action == "APPROVE" else STATUS_DENIED
        row = self.approvals.begin_decision(approval_id, decision, decided_by)
        if row is None:
            raise SessionError(f"Approval {approval_id} not pending — cannot {action.lower()}")
        if row["status"] == STATUS_TIMEOUT:
            self._expire_approval(row)
            raise SessionError("Yêu cầu duyệt đã quá hạn")

        if row["status"] == STATUS_RESPONDING:
            try:
                if self.manager is None:
                    raise SessionError("Agent chưa khởi động CLI")
                self.manager.approve(row["session_id"], row["provider_approval_id"], decision)
            except Exception as exc:
                uncertain = self.approvals.finish_response(
                    approval_id, STATUS_RESPONSE_UNCONFIRMED, decided_by
                )
                if uncertain is not None:
                    self._publish_approval_decision(approval_id, uncertain, decided_by)
                raise SessionError("Không xác nhận được CLI đã nhận quyết định duyệt") from exc
            if self.approvals.finish_response(approval_id, decision, decided_by) is None:
                raise SessionError("Không xác nhận được trạng thái quyết định duyệt")

        self._publish_approval_decision(approval_id, decision, decided_by)

    def _publish_approval_decision(self, approval_id: str, status: str, decided_by: str) -> None:
        self.approvals.audit(approval_id, f"[approval] {approval_id} -> {status} (by {decided_by})")
        self.transport.mirror_approval_decided(approval_id, status, decided_by)

    # --- output loop -------------------------------------------------------------

    def emit_event(
        self, session_id: str, stream: str, text: str, command_id: str | None = None
    ) -> None:
        """Persist event to SQLite first (recovery); flush_output_once ships it.

        ANSI escapes are stripped at the boundary (M10): output cells hold
        plain text; the client renders what it receives as-is. Without an
        explicit command_id the event belongs to the session's running prompt.
        """
        self._last_activity = time.monotonic()
        text = strip_ansi(text)
        if command_id is None:
            current = getattr(self.manager, "current_ref", None)
            command_id = current(session_id) if current else ""
        limit = self.cfg.polling.max_chunk_chars
        for start in range(0, max(len(text), 1), limit):
            chunk = text[start : start + limit]
            seq = self.event_repo.append(
                event_id=f"{self.cfg.host.id}:{int(time.time() * 1000)}:{seq_suffix()}",
                host_id=self.cfg.host.id,
                session_id=session_id,
                stream=stream,
                chunk=chunk,
                command_id=command_id,
            )
            if self._sink is not None:
                self._sink(session_id, stream, chunk)
            logger.debug("Event %s buffered", seq)

    def _flush_all_output(self) -> bool:
        """Push the output recorded so far. False: some of it is still here."""
        last = self.event_repo.last_seq()
        while (rows := self.event_repo.unsynced(limit=1)) and rows[0]["seq"] <= last:
            if not self.flush_output_once():
                return False
        return True

    def flush_output_once(self) -> bool:
        """Push unsynced events through the transport; mark synced on success.
        Returns False when they could not be sent."""
        rows = self.event_repo.unsynced(limit=self.cfg.polling.max_rows_per_flush)
        if not rows:
            return True
        batch = [
            [
                r["event_id"],
                r["seq"],
                r["host_id"],
                r["session_id"],
                r["stream"],
                r["chunk"],
                r["ts"],
                "TRUE",
                r["command_id"],
            ]
            for r in rows
        ]
        try:
            self.transport.append_output(batch)
        except Exception as exc:
            logger.warning("Event flush failed (%d kept): %s", len(rows), exc)
            return False
        self.event_repo.mark_synced([r["seq"] for r in rows])
        logger.debug("Flushed %d events", len(rows))
        self.purge_old_events()
        return True

    def purge_old_events(self) -> int:
        """Retention policy (M10): drop synced events older than N days from
        SQLite and from the output store. Runs at most once per day."""
        days = self.cfg.agent.output_retention_days
        if days <= 0:
            return 0
        now = time.monotonic()
        if now - self._last_purge < 86400:
            return 0
        self._last_purge = now

        removed = self.event_repo.purge_older_than(days)
        if removed:
            logger.info("Purged %d synced events older than %d days", removed, days)
        cutoff = datetime.fromtimestamp(
            datetime.now(UTC).timestamp() - days * 86400, tz=UTC
        ).isoformat()
        try:
            self.transport.purge_output_rows(cutoff)
        except Exception as exc:
            logger.debug("Output purge failed: %s", exc)
        return removed

    # --- heartbeat / registry ------------------------------------------------------

    def heartbeat(self) -> None:
        try:
            self.register_host()
        except Exception as exc:
            logger.warning("Heartbeat failed: %s", exc)

    def read_limits(self) -> None:
        """Ask in the background: the CLI needs seconds. No prompt is sent, so it costs nothing."""
        ask = self.ask_limits
        if ask is None or (self._limits_thread is not None and self._limits_thread.is_alive()):
            return

        def work() -> None:
            try:
                self.transport.mirror_limits([limit.to_json() for limit in ask()])
            except Exception as exc:  # the client keeps showing the last reading and its time
                logger.info("Claude limits not read: %s", exc)

        self._limits_thread = threading.Thread(target=work, name="claude-limits", daemon=True)
        self._limits_thread.start()

    def register_host(self) -> None:
        now = datetime.now(UTC).isoformat()
        self.db.execute(
            """INSERT INTO hosts (host_id, name, status, last_heartbeat, agent_version,
                                  registered_at)
               VALUES (?, ?, 'ONLINE', ?, ?, ?)
               ON CONFLICT(host_id) DO UPDATE SET
                 status = 'ONLINE', last_heartbeat = excluded.last_heartbeat""",
            (self.cfg.host.id, self.cfg.host.name, now, "0.1.0", now),
        )
        # Mirror to the sheet (best effort; SQLite is truth)
        self.transport.mirror_host(
            [self.cfg.host.id, self.cfg.host.name, "ONLINE", now, "0.1.0", now]
        )


_seq_counter = 0


def _effective_action(row: sqlite3.Row) -> str:
    """Action name used by the approval gate, also for typed "/..." commands."""
    action = str(row["action"]).upper()
    if action != "CONTROL":
        return action
    name = str(_parse_payload(row["payload"]).get("name", ""))
    return {
        "/new": "CREATE_SESSION",
        "/stop": "INTERRUPT",
        "/end": "TERMINATE",
        "/delete": "TERMINATE",
        "/resume": "RESUME",
        "/mode": "SET_MODE",
    }.get(name, "")


def _parse_payload(raw: object) -> dict[str, Any]:
    """commands.payload is a JSON string in SQLite; tolerate junk defensively."""
    if not raw:
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    try:
        parsed = json.loads(str(raw))
    except (ValueError, TypeError):
        logger.warning("Command payload is not valid JSON — treating as empty")
        return {}
    return parsed if isinstance(parsed, dict) else {}


def seq_suffix() -> int:
    global _seq_counter
    _seq_counter += 1
    return _seq_counter
