"""Session Manager (M08): multi-session lifecycle over provider adapters.

Responsibilities (main.md M08):
- Session registry backed by SQLite (sessions table) — survives restart.
- create / send_prompt / interrupt / terminate / close, all validated
  (project whitelist + working-dir validation happen before anything runs).
- Provider session mapping: provider_session_id captured from the first
  structured event, persisted for later --resume (M12 recovery).
- Max session limit; closing one session never touches another (E2E-10).

Command action mapping (COMMANDS sheet):
  CREATE_SESSION -> create(provider, project, title)
  SEND_PROMPT    -> provider.send_prompt on the session's provider
  INTERRUPT      -> provider.interrupt (turn abort, process stays alive)
  TERMINATE      -> close provider process, session -> CLOSED
  CLOSE_SESSION  -> alias of TERMINATE (graceful: same path)
  PING           -> no-op success
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Any

from remote_ai_cli.config import AppConfig
from remote_ai_cli.db import Database
from remote_ai_cli.providers.base import (
    EventCallback,
    ProviderEvent,
    ProviderSession,
    ProviderStatus,
    SessionProvider,
)
from remote_ai_cli.repositories import SessionRepository

logger = logging.getLogger(__name__)

# Session statuses stored in the sessions table / SESSIONS sheet.
ST_CREATING = "CREATING"
ST_IDLE = "IDLE"
ST_RUNNING = "RUNNING"
ST_PENDING_APPROVAL = "PENDING_APPROVAL"
ST_ERROR = "ERROR"
ST_CLOSED = "CLOSED"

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

    # --- public API ------------------------------------------------------------

    def create(
        self,
        project_id: str,
        provider: str,
        title: str = "",
        payload: dict[str, Any] | None = None,
    ) -> str:
        """Create a session; returns session_id. Validates project whitelist."""
        payload = payload or {}
        if provider not in self.providers:
            raise SessionError(
                f"Unknown provider {provider!r}. Available: {sorted(self.providers)}"
            )
        proj = self.db.one("SELECT * FROM projects WHERE project_id = ?", (project_id,))
        if proj is None:
            raise SessionError(f"Unknown project {project_id}")
        if not proj["allowed"]:
            raise SessionError(f"Project {project_id} not whitelisted (E2E-15)")

        cwd = str(payload.get("cwd") or proj["working_dir"])
        self._validate_working_dir(cwd, str(proj["host_id"]))

        active = self.sessions.list_active(self.cfg.host.id)
        if len(active) >= self.max_sessions:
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
        handle = self.providers[provider].start(session_id, cwd)
        self.providers[provider].on_event(handle, self._make_callback(session_id))
        self._handles[session_id] = handle
        # Codex assigns the thread id synchronously at start (M07): persist now
        # so a crash before the first event does not lose the resume id (M12).
        if handle.provider_session_id:
            self.db.execute(
                "UPDATE sessions SET provider_session_id = ? WHERE session_id = ?",
                (handle.provider_session_id, session_id),
            )
        if handle.status == ProviderStatus.ERROR:
            self._log(session_id, "system", f"[agent] provider start failed: {handle.last_error}")
        self._sync_status(session_id, handle.status)
        self._log(session_id, "system", f"[agent] session {session_id} created ({provider})")
        return session_id

    def send_prompt(self, session_id: str, prompt: str) -> None:
        handle = self._live_handle(session_id)
        if not prompt or not prompt.strip():
            raise SessionError("Empty prompt")
        self._sync_status(session_id, ProviderStatus.RUNNING)
        self.providers[handle.provider].send_prompt(handle, prompt)

    def interrupt(self, session_id: str) -> None:
        handle = self._live_handle(session_id)
        self.providers[handle.provider].interrupt(handle)
        self._log(session_id, "system", "[agent] interrupt requested")

    def approve(self, session_id: str, approval_id: str, decision: str) -> None:
        """Answer a pending provider approval (M11 approval workflow).

        decision: "approve" | "deny" — mapped to the provider's vocabulary.
        """
        handle = self._live_handle(session_id)
        approve = decision.strip().lower() in ("approve", "approved", "accept", "yes", "true")
        if decision.strip().lower() not in ("approve", "approved", "accept", "yes", "true"):
            # anything else (deny/denied/reject/no/false) counts as deny
            approve = False
        resolver = getattr(self.providers[handle.provider], "resolve_approval", None)
        if resolver is None:
            raise SessionError(f"Provider {handle.provider!r} does not support approvals")
        resolver(handle, approval_id, approve)
        self._log(
            session_id,
            "system",
            f"[agent] approval {approval_id} -> {'APPROVED' if approve else 'DENIED'}",
        )

    def terminate(self, session_id: str) -> None:
        handle = self._handles.pop(session_id, None)
        if handle is None:
            row = self.sessions.get(session_id)
            if row is None:
                raise SessionError(f"Unknown session {session_id}")
            return  # already gone; idempotent
        try:
            self.providers[handle.provider].close(handle)
        finally:
            self.sessions.set_status(session_id, ST_CLOSED)
            self._log(session_id, "system", f"[agent] session {session_id} terminated")

    def status(self, session_id: str) -> dict[str, Any]:
        row = self.sessions.get(session_id)
        if row is None:
            raise SessionError(f"Unknown session {session_id}")
        return dict(row)

    def list_sessions(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.sessions.list_active(self.cfg.host.id)]

    def close_all(self) -> None:
        """Agent shutdown path: close every provider process."""
        for session_id in list(self._handles):
            try:
                self.terminate(session_id)
            except Exception as exc:
                logger.warning("Close session %s failed: %s", session_id, exc)

    # --- reconciliation ------------------------------------------------------------

    def reconcile_boot(self) -> None:
        """After an agent restart, provider processes are gone. Mark non-closed
        sessions ERROR with a clear reason instead of pretending they are live."""
        for row in self.sessions.list_active(self.cfg.host.id):
            self.sessions.set_status(row["session_id"], ST_ERROR)
            self._log(
                row["session_id"],
                "system",
                "[agent] agent restarted — session needs a new prompt process "
                "(provider_session_id kept for resume)",
            )

    # --- internals -----------------------------------------------------------------

    def _make_callback(self, session_id: str) -> EventCallback:
        def cb(handle: ProviderSession, event: ProviderEvent) -> None:
            if event.kind == "approval_request":
                # M11: surface the approval request + flip session status.
                self._on_event_compat(session_id, "system", event.text)
                self._sync_status(session_id, ProviderStatus.PENDING_APPROVAL)
                return
            if event.kind in ("text", "result", "system", "log"):
                stream = "stdout" if event.kind == "text" else "system"
                self._on_event_compat(session_id, stream, event.text)
            if event.is_result or handle.status in (
                ProviderStatus.RUNNING,
                ProviderStatus.PENDING_APPROVAL,
            ):
                self._sync_status(session_id, handle.status)
            # Provider session id -> persist. Claude only emits it on events,
            # but codex assigns the thread id at start(); always upsert so
            # recovery (M12) can resume it.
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

        return cb

    def _on_event_compat(self, session_id: str, stream: str, text: str) -> None:
        if self._on_event is not None:
            self._on_event(session_id, stream, text)

    def _sync_status(self, session_id: str, status: ProviderStatus) -> None:
        stored = _STATUS_MAP.get(status, ST_RUNNING)
        self.sessions.set_status(session_id, stored)

    def _live_handle(self, session_id: str) -> ProviderSession:
        handle = self._handles.get(session_id)
        if handle is None:
            row = self.sessions.get(session_id)
            if row is None:
                raise SessionError(f"Unknown session {session_id}")
            raise SessionError(
                f"Session {session_id} has no live process "
                f"(status={row['status']}) — send CREATE_SESSION first"
            )
        return handle

    def _validate_working_dir(self, cwd: str, project_host_id: str) -> None:
        """Working dir must be absolute and (when configured) under an allowed
        root — prevents a malicious payload cwd from escaping the whitelist."""
        if project_host_id != self.cfg.host.id:
            raise SessionError(f"Project belongs to host {project_host_id}, not {self.cfg.host.id}")
        if not cwd or not _is_absolute(cwd):
            raise SessionError(f"Working dir must be an absolute path: {cwd!r}")
        roots = self.cfg.agent.project_root_dirs
        if roots:
            resolved = _norm(cwd)
            if not any(resolved.startswith(_norm(r)) for r in roots):
                raise SessionError(f"Working dir {cwd!r} outside allowed roots {roots} (E2E-15)")

    def _log(self, session_id: str, stream: str, text: str) -> None:
        self._on_event_compat(session_id, stream, text)


def _is_absolute(path: str) -> bool:
    import os

    return os.path.isabs(path)


def _norm(path: str) -> str:
    import os

    p = os.path.normpath(path)
    # Case-insensitive compare on Windows, keep trailing separator off.
    return os.path.normcase(os.path.normpath(p)).rstrip(os.sep)
