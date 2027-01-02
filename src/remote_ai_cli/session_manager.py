"""Session Manager (M08): multi-session lifecycle over provider adapters.

- Session registry backed by SQLite (sessions table) — survives restart.
- create / send_prompt / interrupt / terminate / close, validated against the
  AI-server project whitelist. The working dir always comes from the project
  row in SQLite; command payloads cannot override it (S1-3).
- provider_session_id is persisted and used to resume after a restart
  (claude `--resume`, codex `thread/resume`), M12.
- Max session limit; closing one session never touches another (E2E-10).
- Sessions whose provider process died are closed out of the limit (B9).
"""

from __future__ import annotations

import logging
import os
import threading
import uuid
from collections import deque
from collections.abc import Callable
from typing import Any

from remote_ai_cli.config import AppConfig
from remote_ai_cli.db import Database
from remote_ai_cli.paths import path_under_root
from remote_ai_cli.providers.base import (
    EventCallback,
    ProviderEvent,
    ProviderSession,
    ProviderStatus,
    SessionProvider,
)
from remote_ai_cli.repositories import SessionRepository

logger = logging.getLogger(__name__)

# Session statuses stored in the sessions table / sheet.
ST_CREATING = "CREATING"
ST_IDLE = "IDLE"
ST_RUNNING = "RUNNING"
ST_PENDING_APPROVAL = "PENDING_APPROVAL"
ST_ERROR = "ERROR"
ST_CLOSED = "CLOSED"

# Statuses that consume a slot against max_sessions.
_LIVE_STATUSES = (ST_CREATING, ST_IDLE, ST_RUNNING, ST_PENDING_APPROVAL)

# /mode values per provider, from most to least restrictive. The last entry of
# each list bypasses the permission system and can never be selected remotely.
_MODES: dict[str, tuple[str, ...]] = {
    "claude": ("plan", "dontAsk", "default", "acceptEdits", "bypassPermissions"),
    "codex": ("read-only", "workspace-write", "danger-full-access"),
}

_STATUS_MAP: dict[ProviderStatus, str] = {
    ProviderStatus.CREATING: ST_CREATING,
    ProviderStatus.IDLE: ST_IDLE,
    ProviderStatus.RUNNING: ST_RUNNING,
    ProviderStatus.PENDING_APPROVAL: ST_PENDING_APPROVAL,
    ProviderStatus.ERROR: ST_ERROR,
    ProviderStatus.CLOSED: ST_CLOSED,
}


class SessionError(Exception):
    """User-facing session error (bad project, unknown session, limit hit...)."""


class SessionManager:
    def __init__(
        self,
        cfg: AppConfig,
        db: Database,
        providers: dict[str, SessionProvider],
        on_event: Callable[[str, str, str], None] | None = None,
        max_sessions: int = 10,
    ) -> None:
        self.cfg = cfg
        self.db = db
        self.providers = providers
        self.sessions = SessionRepository(db)
        self._on_event = on_event
        self._handles: dict[str, ProviderSession] = {}
        self.max_sessions = max_sessions
        # Prompts awaiting their turn result, oldest first: session -> command ids.
        self._turns: dict[str, deque[str]] = {}
        self._turns_lock = threading.Lock()
        # Called as (session_id, command_id, error) when a prompt's turn ends.
        self.on_turn_end: Callable[[str, str, str], None] | None = None
        # Called as (session_id, provider_approval_id) when a provider request
        # can no longer be answered; an empty id means all of the session's.
        self.on_approvals_void: Callable[[str, str], None] | None = None

    # --- turn tracking ---------------------------------------------------------

    def current_ref(self, session_id: str) -> str:
        """Command id whose reply the session's output belongs to."""
        with self._turns_lock:
            queue = self._turns.get(session_id)
            return queue[0] if queue else ""

    def is_pending(self, ref: str) -> bool:
        with self._turns_lock:
            return any(ref in queue for queue in self._turns.values())

    def _end_turn(self, session_id: str, error: str = "") -> None:
        with self._turns_lock:
            queue = self._turns.get(session_id)
            ref = queue.popleft() if queue else ""
        if ref and self.on_turn_end is not None:
            self.on_turn_end(session_id, ref, error)

    def _void_approvals(self, session_id: str, provider_approval_id: str = "") -> None:
        if self.on_approvals_void is not None:
            self.on_approvals_void(session_id, provider_approval_id)

    def _fail_turns(self, session_id: str, reason: str) -> None:
        while self.current_ref(session_id):
            self._end_turn(session_id, reason)

    # --- public API ------------------------------------------------------------

    def create(
        self,
        project_id: str,
        provider: str,
        title: str = "",
        payload: dict[str, Any] | None = None,
    ) -> str:
        """Create a session; returns session_id. Working dir comes from the
        project row only — payload cannot point it elsewhere."""
        payload = payload or {}
        if provider not in self.providers:
            available = ", ".join(sorted(self.providers)) or "không có"
            raise SessionError(f"AI Server chưa cài hoặc chưa bật {provider}. Đang có: {available}")
        proj = self.db.one(
            "SELECT * FROM projects WHERE project_id = ? AND host_id = ?",
            (project_id, self.cfg.host.id),
        )
        if proj is None:
            raise SessionError(f"Unknown project {project_id}")
        if not proj["allowed"]:
            raise SessionError(f"Project {project_id} not whitelisted (E2E-15)")

        cwd = str(proj["working_dir"])
        self._validate_working_dir(cwd, str(proj["host_id"]))

        live = self.sessions.count_live(self.cfg.host.id)
        if live >= self.max_sessions:
            raise SessionError(f"Session limit reached ({self.max_sessions}) — close one first")

        session_id = str(payload.get("session_id") or uuid.uuid4())
        self.sessions.upsert(
            session_id,
            self.cfg.host.id,
            project_id,
            provider,
            title=title,
            status=ST_CREATING,
        )
        try:
            handle = self.providers[provider].start(session_id, cwd)
            if handle.status == ProviderStatus.ERROR:
                self.providers[provider].close(handle)
                raise RuntimeError(handle.last_error or "provider start failed")
        except Exception as exc:
            # Nothing was started: leave no half-created session behind.
            self.db.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
            raise SessionError(f"Không khởi động được {provider}: {exc}") from exc
        self._handles[session_id] = handle
        self.providers[provider].on_event(handle, self._make_callback(session_id, handle))
        # Codex assigns the thread id synchronously at start (M07): persist now
        # so a crash before the first event does not lose the resume id (M12).
        if handle.provider_session_id:
            self.db.execute(
                "UPDATE sessions SET provider_session_id = ? WHERE session_id = ?",
                (handle.provider_session_id, session_id),
            )
        self._sync_status(session_id, handle.status)
        self._log(session_id, "system", f"[agent] session {session_id} created ({provider})")
        return session_id

    def send_prompt(self, session_id: str, prompt: str, ref: str = "") -> None:
        handle = self._live_handle(session_id)
        if not prompt or not prompt.strip():
            raise SessionError("Empty prompt")
        self._sync_status(session_id, self._busy_status(handle))
        with self._turns_lock:
            self._turns.setdefault(session_id, deque()).append(ref)
        try:
            self.providers[handle.provider].send_prompt(handle, prompt)
        except Exception:
            with self._turns_lock:
                queue = self._turns.get(session_id)
                if queue and ref in queue:
                    queue.remove(ref)
            self._sync_status(session_id, handle.status)  # not RUNNING after all
            raise

    def interrupt(self, session_id: str) -> None:
        handle = self._live_handle(session_id)
        self.providers[handle.provider].interrupt(handle)
        self._log(session_id, "system", "[agent] interrupt requested")

    def approve(self, session_id: str, approval_id: str, decision: str) -> None:
        """Send the decision to the live process that asked for it."""
        handle = self._handles.get(session_id)
        if handle is None or handle.status in (ProviderStatus.ERROR, ProviderStatus.CLOSED):
            raise SessionError(f"No live provider for approval {approval_id}")
        approve = decision.strip().lower() in ("approve", "approved", "accept", "yes", "true")
        resolver = getattr(self.providers[handle.provider], "resolve_approval", None)
        if resolver is None:
            raise SessionError(f"Provider {handle.provider!r} does not support approvals")
        resolver(handle, approval_id, approve)
        # The write succeeded. Bookkeeping here must not change that outcome.
        try:
            pending = getattr(self.providers[handle.provider], "has_pending_approval", None)
            if pending is None or not pending(handle):
                self.sessions.set_status(session_id, ST_RUNNING, if_current=ST_PENDING_APPROVAL)
        except Exception:
            logger.exception("Could not update session status after answering %s", approval_id)

    def _busy_status(self, handle: ProviderSession) -> ProviderStatus:
        """A prompt queued behind an approval does not end the waiting."""
        pending = getattr(self.providers[handle.provider], "has_pending_approval", None)
        waiting = pending(handle) if pending else handle.status == ProviderStatus.PENDING_APPROVAL
        return ProviderStatus.PENDING_APPROVAL if waiting else ProviderStatus.RUNNING

    def clear(self, session_id: str) -> None:
        """/clear: same session and history on the sheet, empty AI context."""
        row = self.sessions.get(session_id)
        if row is None:
            raise SessionError(f"Unknown session {session_id}")
        if row["status"] in (ST_RUNNING, ST_PENDING_APPROVAL):
            raise SessionError("Session đang chạy — /stop hoặc chờ xong rồi /clear")
        self._check_room(row)
        self._drop_handle(session_id)
        self.db.execute(
            "UPDATE sessions SET provider_session_id = '' WHERE session_id = ?", (session_id,)
        )
        updated = self.sessions.get(session_id)
        assert updated is not None
        try:
            self._resume(updated)
        except Exception:
            # Nothing was started, so /resume must still find the conversation.
            self.db.execute(
                "UPDATE sessions SET provider_session_id = ? WHERE session_id = ?",
                (row["provider_session_id"], session_id),
            )
            raise

    def _check_room(self, row: Any) -> None:
        """A session that is not live takes a slot when it starts again."""
        full = self.sessions.count_live(self.cfg.host.id) >= self.max_sessions
        if row["status"] not in _LIVE_STATUSES and full:
            raise SessionError(f"Session limit reached ({self.max_sessions}) — close one first")

    def usage(self, session_id: str) -> str:
        """Model / context line for /status; empty without a live process."""
        handle = self._handles.get(session_id)
        if handle is None:
            return ""
        info = getattr(self.providers[handle.provider], "info", None)
        text = info(handle) if info else ""
        return f" · {text}" if text else ""

    def terminate(self, session_id: str) -> None:
        handle = self._handles.pop(session_id, None)
        self._void_approvals(session_id)
        if handle is None:
            row = self.sessions.get(session_id)
            if row is None:
                raise SessionError(f"Unknown session {session_id}")
            # No live process: mark closed so the slot is freed (B9).
            if row["status"] in _LIVE_STATUSES:
                self.sessions.set_status(session_id, ST_CLOSED)
                self._log(session_id, "system", f"[agent] session {session_id} closed")
            self._fail_turns(session_id, "Session đã đóng")
            return  # already gone; idempotent
        try:
            self.providers[handle.provider].close(handle)
        finally:
            self.sessions.set_status(session_id, ST_CLOSED)
            self._log(session_id, "system", f"[agent] session {session_id} terminated")
            self._fail_turns(session_id, "Session đã đóng")

    def delete(self, session_id: str) -> None:
        """/delete: forget the session and its history. The conversation that
        the AI CLI keeps in its own files stays. A session that could not be
        created is known to the sheet only, and is deleted there as well."""
        if self.sessions.get(session_id) is not None:
            self.terminate(session_id)
        self.sessions.delete(session_id, self.cfg.host.id)

    def resume(self, session_id: str) -> bool:
        """/resume a closed or failed session. False when it is already live."""
        row = self.sessions.get(session_id)
        if row is None:
            raise SessionError(f"Unknown session {session_id}")
        handle = self._handles.get(session_id)
        if handle is not None:
            if handle.status not in (ProviderStatus.ERROR, ProviderStatus.CLOSED):
                return False
            self._drop_handle(session_id)
        self._check_room(row)
        self._resume(row)
        return True

    def adopt(self, project_id: str, provider: str, provider_session_id: str, title: str) -> str:
        """Continue a conversation that was started outside the agent."""
        if not provider_session_id:
            raise SessionError("Thiếu mã session")
        known = self.db.one(
            "SELECT session_id FROM sessions WHERE provider = ? AND provider_session_id = ?",
            (provider, provider_session_id),
        )
        if known is not None:
            self.resume(str(known["session_id"]))
            return str(known["session_id"])
        session_id = str(uuid.uuid4())
        self.sessions.upsert(
            session_id,
            self.cfg.host.id,
            project_id,
            provider,
            title=title,
            status=ST_CLOSED,
            provider_session_id=provider_session_id,
        )
        try:
            self.resume(session_id)
        except Exception:
            # Nothing was continued: leave no dead session behind.
            self._drop_handle(session_id)
            self.db.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
            raise
        return session_id

    def set_mode(self, session_id: str, mode: str) -> None:
        """Change the permission mode, never above the AI-server configuration."""
        row = self.sessions.get(session_id)
        if row is None:
            raise SessionError(f"Unknown session {session_id}")
        provider = str(row["provider"])
        order = _MODES.get(provider, ())
        if provider == "claude":
            ceiling = self.cfg.agent.claude.permission_mode or "default"
            fallback = "default"
        else:
            ceiling = self.cfg.agent.codex.sandbox or "read-only"
            fallback = "read-only"
        limit = order.index(ceiling if ceiling in order else fallback) if order else -1
        allowed = order[: min(limit + 1, len(order) - 1)]
        if mode not in allowed:
            raise SessionError(
                f"Chế độ không hợp lệ hoặc vượt mức của AI Server. Được chọn: {allowed}"
            )
        if row["status"] in (ST_RUNNING, ST_PENDING_APPROVAL):
            raise SessionError("Session đang chạy — /stop hoặc chờ xong rồi đổi chế độ")
        self.db.execute("UPDATE sessions SET mode = ? WHERE session_id = ?", (mode, session_id))
        if session_id in self._handles:
            # The mode is a process start option: restart and reattach.
            self._drop_handle(session_id)
            updated = self.sessions.get(session_id)
            assert updated is not None
            self._resume(updated)

    def _drop_handle(self, session_id: str) -> None:
        handle = self._handles.pop(session_id, None)
        if handle is not None:
            self._void_approvals(session_id)
            self.providers[handle.provider].close(handle)

    def status(self, session_id: str) -> dict[str, Any]:
        row = self.sessions.get(session_id)
        if row is None:
            raise SessionError(f"Unknown session {session_id}")
        return dict(row)

    def close_all(self) -> None:
        """Agent shutdown path: close every provider process."""
        for session_id in list(self._handles):
            try:
                self.terminate(session_id)
            except Exception as exc:
                logger.warning("Close session %s failed: %s", session_id, exc)

    # --- reconciliation ------------------------------------------------------------

    def reconcile_boot(self) -> None:
        """After an agent restart, provider processes are gone. Mark live
        sessions ERROR (they can be /resume'd); closed sessions stay CLOSED."""
        for row in self.sessions.list_active(self.cfg.host.id):
            if row["status"] not in _LIVE_STATUSES:
                continue
            self.sessions.set_status(row["session_id"], ST_ERROR)
            self._log(
                row["session_id"],
                "system",
                "[agent] agent restarted — use /resume to continue "
                "(provider_session_id kept for resume)",
            )

    # --- internals -----------------------------------------------------------------

    def _resume(self, row: Any) -> None:
        """Re-attach a provider session from its persisted provider id (B8).

        The provider decides how: claude spawns `--resume <id>`, codex calls
        `thread/resume`. The provider is responsible for reading the id from
        the stored row when it starts with one.
        """
        provider_name = str(row["provider"])
        provider = self.providers.get(provider_name)
        if provider is None:
            raise SessionError(f"Provider {provider_name!r} is not configured")
        session_id = str(row["session_id"])
        if not self.sessions.is_project_allowed(str(row["project_id"])):
            raise SessionError(f"Project {row['project_id']} not whitelisted (E2E-15)")
        project = self.db.one("SELECT * FROM projects WHERE project_id = ?", (row["project_id"],))
        cwd = str(project["working_dir"]) if project else ""
        if not cwd or not _is_absolute(cwd):
            raise SessionError(f"Project {row['project_id']} has no usable working dir")
        # Pass the persisted provider id so the provider reattaches (B8):
        # claude spawns `--resume <id>`, codex calls `thread/resume`.
        self._validate_working_dir(cwd, str(project["host_id"]) if project else "")
        self.sessions.set_status(session_id, ST_CREATING)
        options: dict[str, Any] = {"resume": str(row["provider_session_id"] or "") or None}
        if row["mode"]:
            options["mode"] = str(row["mode"])
        try:
            handle = provider.start(session_id, cwd, **options)
        except Exception as exc:
            self.sessions.set_status(session_id, ST_ERROR)
            raise SessionError(f"resume failed: {exc}") from exc
        self._handles[session_id] = handle
        try:
            if handle.status == ProviderStatus.ERROR:
                raise SessionError(handle.last_error or "resume failed")
            # Raises when the CLI ended right after it started.
            provider.on_event(handle, self._make_callback(session_id, handle))
        except Exception as exc:
            handle.status = ProviderStatus.ERROR
            self.sessions.set_status(session_id, ST_ERROR)
            if isinstance(exc, SessionError):
                raise
            raise SessionError(f"resume failed: {exc}") from exc
        if handle.provider_session_id:
            self.db.execute(
                "UPDATE sessions SET provider_session_id = ? WHERE session_id = ?",
                (handle.provider_session_id, session_id),
            )
        self._sync_status(session_id, handle.status)
        self._log(session_id, "system", f"[agent] session {session_id} resumed")

    def _make_callback(self, session_id: str, owner: ProviderSession) -> EventCallback:
        def cb(handle: ProviderSession, event: ProviderEvent) -> None:
            if self._handles.get(session_id) is not owner:
                return  # late event from a closed or replaced process
            if event.kind == "approval_request":
                # M11/B5: surface the request, flip session status, and record
                # it so /ok /no have a row to decide on.
                self._on_event_compat(
                    session_id,
                    "reply",
                    f"[chờ duyệt] {event.text} — "
                    "trên Sheet: gõ /ok <mã> hoặc /no <mã>, mã ở dòng 3",
                )
                self._sync_status(session_id, ProviderStatus.PENDING_APPROVAL)
                record = getattr(self, "_record_provider_approval", None)
                if record is not None and event.approval_id:
                    try:
                        record(session_id, handle.provider, event)
                    except Exception as exc:
                        logger.warning("Recording provider approval failed: %s", exc)
                return
            if event.kind == "approval_cancelled":
                self._void_approvals(session_id, event.approval_id or "")
                self._sync_status(session_id, handle.status)
                return
            if event.kind in ("text", "tool", "result", "system", "log"):
                # "tool" lines say what the AI did: they belong in the reply.
                stream = "stdout" if event.kind in ("text", "tool") else "system"
                self._on_event_compat(session_id, stream, event.text)
            if event.is_result or handle.status in (
                ProviderStatus.RUNNING,
                ProviderStatus.PENDING_APPROVAL,
                ProviderStatus.ERROR,
            ):
                self._sync_status(session_id, handle.status)
            # Provider session id -> persist for resume (M12).
            pid = event.provider_session_id or handle.provider_session_id
            if pid:
                self.db.execute(
                    """UPDATE sessions SET provider_session_id = ?
                       WHERE session_id = ?
                         AND (provider_session_id IS NULL
                              OR provider_session_id = ''
                              OR provider_session_id != ?)""",
                    (pid, session_id, pid),
                )
            if event.is_result:
                self._void_approvals(session_id)
                self._end_turn(session_id, (event.text or "lỗi") if event.is_error else "")
                if self.current_ref(session_id):
                    # The next queued prompt starts now. Reporting IDLE/ERROR
                    # would make the sheet fail it.
                    self._sync_status(session_id, ProviderStatus.RUNNING)
            elif handle.status == ProviderStatus.ERROR:
                self._void_approvals(session_id)
                self._fail_turns(session_id, handle.last_error or "provider error")

        return cb

    def _on_event_compat(self, session_id: str, stream: str, text: str) -> None:
        if self._on_event is not None:
            self._on_event(session_id, stream, text)

    def _sync_status(self, session_id: str, status: ProviderStatus) -> None:
        stored = _STATUS_MAP.get(status, ST_RUNNING)
        self.sessions.set_status(session_id, stored)

    def _live_handle(self, session_id: str) -> ProviderSession:
        handle = self._handles.get(session_id)
        if handle is not None:
            return handle
        row = self.sessions.get(session_id)
        if row is None:
            raise SessionError(f"Unknown session {session_id}")
        if row["status"] == ST_ERROR and row["provider_session_id"]:
            # Auto-resume the provider thread/process on first use (B8, M12):
            # the agent restarted but the conversation history is intact.
            try:
                self._resume(row)
            except Exception as exc:
                raise SessionError(
                    f"Session {session_id} resume failed ({exc}) — check the provider CLI"
                ) from exc
            handle = self._handles.get(session_id)
            if handle is not None:
                return handle
        raise SessionError(
            f"Session {session_id} has no live process (status={row['status']}) "
            "— use /resume or create a new session"
        )

    def _validate_working_dir(self, cwd: str, project_host_id: str) -> None:
        """Host check; absolute path is guaranteed by config validation.
        When project_root_dirs is set (extra hardening), the dir must live
        inside one of the roots — directory-aware comparison (B6)."""
        if project_host_id != self.cfg.host.id:
            raise SessionError(f"Project belongs to host {project_host_id}, not {self.cfg.host.id}")
        if not cwd or not _is_absolute(cwd):
            raise SessionError(f"Working dir must be an absolute path: {cwd!r}")
        roots = self.cfg.agent.project_root_dirs
        if roots and not any(path_under_root(cwd, r) for r in roots):
            raise SessionError(f"Working dir {cwd!r} outside allowed roots {roots} (E2E-15)")

    def _log(self, session_id: str, stream: str, text: str) -> None:
        self._on_event_compat(session_id, stream, text)


def _is_absolute(path: str) -> bool:
    return os.path.isabs(path)


def attach_approval_recorder(
    manager: SessionManager,
    record: Callable[[str, str, ProviderEvent], None],
) -> None:
    """Wire the SessionManager to an approval store (AgentCore does this).

    Kept as a function so SessionManager stays free of an ApprovalManager
    import and tests can skip the wiring.
    """
    manager._record_provider_approval = record  # type: ignore[attr-defined]
