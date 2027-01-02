"""AppsScriptTransport (S3-2): the v3.0 Transport implementation.

Commands, output, sessions and
heartbeat go through the Apps Script Web App (doPost), never through the
Google Sheets API. The Sheet sends approval decisions with an explicit request ID.

Command mapping (client rows -> agent actions):
  typed text not starting with "/"        -> SEND_PROMPT {prompt}
  "/new <project> <provider> [title]"     -> CREATE_SESSION
  "/stop" "/end" "/delete" "/resume" "/status" "/mode" "/open" "/help"
  "/projects"                             -> CONTROL <name> (dispatcher S3-4/5)
  "/approval-confirm approve|deny <id>"  -> CONTROL /ok or /no for that ID
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime
from typing import Any

from remote_ai_cli.apps_script_client import AppsScriptClient, AppsScriptError
from remote_ai_cli.transport import RemoteCommand

logger = logging.getLogger(__name__)

# Characters of output per request: keeps the JSON body under the client cap.
MAX_CHARS_PER_SYNC = 200_000

# Control commands recognized from typed text (main.md §3.1).
CONTROL_NAMES = frozenset(
    {
        "/help",
        "/projects",
        "/new",
        "/open",
        "/status",
        "/stop",
        "/end",
        "/delete",
        "/resume",
        "/mode",
        "/ok",
        "/no",
        "/clear",
        "/compact",
        "/context",
        "/model",
    }
)


def classify_typed(text: str) -> tuple[str, dict[str, Any]]:
    """Turn one typed cell value into (action, payload).

    Unknown "/..." commands map to UNKNOWN_COMMAND so the dispatcher can
    report them back instead of sending them to the AI.
    """
    raw = str(text or "").strip()
    if not raw:
        return "", {}
    if not raw.startswith("/"):
        return "SEND_PROMPT", {"prompt": raw}
    parts = raw.split()
    name = parts[0].lower()
    args = parts[1:]
    if name not in CONTROL_NAMES:
        return "UNKNOWN_COMMAND", {"text": raw}
    payload: dict[str, Any] = {}
    if name == "/new" and len(args) >= 2:
        payload = {"project_id": args[0], "provider": args[1], "title": " ".join(args[2:])}
    elif name == "/mode" and args:
        payload = {"mode": args[0]}
    elif name == "/no" and args:
        payload = {"reason": " ".join(args)}
    return "CONTROL", {"name": name, "args": args, **payload}


def _age(created: Any, now: Any) -> float:
    """Seconds between two server timestamps, so the AI server's clock is irrelevant."""
    try:
        delta = datetime.fromisoformat(str(now)) - datetime.fromisoformat(str(created))
    except (ValueError, TypeError):
        return 0.0
    return delta.total_seconds()


class AppsScriptTransport:
    def __init__(
        self,
        client: AppsScriptClient,
        host_id: str,
        max_output_rows_per_sync: int = 50,
    ) -> None:
        self.client = client
        self.host_id = host_id
        self.pending_approval_ids: tuple[str, ...] | None = None
        self._max_output_rows = max_output_rows_per_sync
        # Pending mirrors accumulated between syncs (best-effort).
        self._pending_command_updates: list[dict[str, Any]] = []
        self._pending_sessions: dict[str, dict[str, Any]] = {}
        self._pending_approvals: list[dict[str, Any]] = []
        self._pending_projects: list[dict[str, str]] | None = None
        self._pending_limits: list[dict[str, Any]] = []
        # Turn results are mirrored from provider reader threads.
        self._lock = threading.Lock()

    # --- commands ------------------------------------------------------------------

    def fetch_commands(self) -> list[RemoteCommand]:
        result = self.client.sync()
        pending_ids = result.get("pending_approval_ids")
        if isinstance(pending_ids, list):
            self.pending_approval_ids = tuple(
                approval_id for approval_id in pending_ids if isinstance(approval_id, str)
            )
        else:
            self.pending_approval_ids = None
        commands: list[RemoteCommand] = []
        for row in result.get("commands", []):
            command_id = str(row.get("command_id") or row.get("row_id") or "")
            if not command_id:
                continue
            action, payload = self._decode(row)
            commands.append(
                RemoteCommand(
                    command_id=command_id,
                    created_at=str(row.get("created_at") or ""),
                    host_id=self.host_id,
                    session_id=str(row.get("session_id") or ""),
                    action=action,
                    payload=payload,
                    ref=row.get("row_id"),
                    age_seconds=_age(row.get("created_at"), result.get("server_time")),
                )
            )
        return commands

    @staticmethod
    def _decode(row: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """The Web App sends the text to execute in `content`. `prompt` marks an
        expanded sample command, which is a prompt even if it starts with "/"."""
        content = str(row.get("content") or "")
        if row.get("prompt"):
            return "SEND_PROMPT", {"prompt": content}
        parts = content.split(maxsplit=3)
        if len(parts) >= 3 and parts[0] == "/approval-confirm":
            _, decision, approval_id, *reason = parts
            if approval_id == row.get("approval_id"):
                if decision == "approve" and not reason:
                    return "CONTROL", {"name": "/ok", "approval_id": approval_id}
                if decision == "deny":
                    return "CONTROL", {
                        "name": "/no",
                        "approval_id": approval_id,
                        "reason": reason[0] if reason else "",
                    }
        action, payload = classify_typed(content)
        if action == "CONTROL" and payload["name"] in ("/ok", "/no"):
            # Older Sheets selected the ID while processing the edit, not at input time.
            return "UNKNOWN_COMMAND", {"text": content}
        return action, payload

    def mark_claimed(self, ref: Any) -> None:
        if ref is None:
            return
        with self._lock:
            self._pending_command_updates.append({"command_id": str(ref), "status": "CLAIMED"})

    def mark_finished(self, ref: Any, status: str, error: str = "") -> None:
        if ref is None:
            return
        with self._lock:
            self._pending_command_updates.append(
                {"command_id": str(ref), "status": status, "error": error[:4000]}
            )

    # --- output -----------------------------------------------------------------------

    def append_output(self, rows: list[list[Any]]) -> None:
        """rows: [event_id, seq, host_id, session_id, stream, chunk, ts, synced,
        command_id]. Raises on failure; resending is safe (deduped by event_id)."""
        batch: list[dict[str, Any]] = []
        size = 0
        for r in rows:
            chunk = str(r[5])
            full = len(batch) >= self._max_output_rows or size + len(chunk) > MAX_CHARS_PER_SYNC
            if batch and full:
                self.client.sync(events=batch)
                batch, size = [], 0
            batch.append(
                {
                    "event_id": str(r[0]),
                    "session_id": str(r[3]),
                    "stream": str(r[4]),
                    "chunk": chunk,
                    "ts": str(r[6]),
                    "command_id": str(r[8]) if len(r) > 8 else "",
                }
            )
            size += len(chunk)
        if batch:
            self.client.sync(events=batch)

    # --- mirrors ------------------------------------------------------------------------

    def mirror_host(self, row: list[Any]) -> None:
        limits = self._pending_limits
        self.client.sync(heartbeat=True, limits=limits)
        if self._pending_limits is limits:  # not replaced by a newer reading meanwhile
            self._pending_limits = []

    def mirror_limits(self, limits: list[dict[str, Any]]) -> None:
        self._pending_limits = limits

    def mirror_session(self, session_id: str, row: dict[str, Any]) -> None:
        with self._lock:
            self._pending_sessions[session_id] = dict(row)

    def mirror_projects(self, projects: list[dict[str, str]]) -> None:
        with self._lock:
            self._pending_projects = list(projects)

    def mirror_approval_new(self, row: dict[str, Any]) -> None:
        approval_id = str(row.get("approval_id") or "")
        if not approval_id:
            return
        self._queue_approval(
            {
                "approval_id": approval_id,
                "status": str(row.get("status") or "PENDING"),
                "decided_by": "",
                "detail": str(row.get("detail") or ""),
                "session_id": str(row.get("session_id") or ""),
                "action": str(row.get("action") or ""),
            }
        )

    def mirror_approval_decided(self, approval_id: str, status: str, decided_by: str) -> None:
        self._queue_approval(
            {"approval_id": approval_id, "status": status, "decided_by": decided_by}
        )

    def _queue_approval(self, item: dict[str, Any]) -> None:
        with self._lock:
            self._pending_approvals.append(item)

    # --- housekeeping -------------------------------------------------------------------------

    def health_check(self) -> bool:
        return self.client.health_check()

    def setup_layout(self) -> None:
        """Best-effort: a wrong layout must not keep the agent from starting."""
        try:
            self.client.setup_layout()
        except AppsScriptError as exc:
            logger.warning(
                "Sheet layout setup failed (%s); deploy a new Web App version "
                "or run setupRai in the Apps Script editor",
                exc,
            )

    def purge_output_rows(self, cutoff_iso: str) -> None:
        self.client.sync(purge_before=cutoff_iso)

    # --- flush (called by AgentCore loop) --------------------------------------------------------

    def flush_pending(self, send_output: Callable[[], bool] | None = None) -> None:
        """Ship accumulated command/session/approval mirrors in one sync."""
        with self._lock:
            command_updates = self._pending_command_updates
            sessions = self._pending_sessions
            approvals = self._pending_approvals
            projects = self._pending_projects
            self._pending_projects = None
            self._pending_command_updates = []
            self._pending_sessions = {}
            self._pending_approvals = []
        if not (command_updates or sessions or approvals) and projects is None:
            return
        try:
            if send_output is not None and not send_output():
                raise AppsScriptError("output not sent yet")
            self.client.sync(
                command_updates=command_updates,
                sessions=list(sessions.values()),
                approvals=approvals,
                projects=projects,
            )
        except Exception as exc:
            # Put everything back, older entries first, for the next flush.
            with self._lock:
                self._pending_command_updates = command_updates + self._pending_command_updates
                self._pending_sessions = {**sessions, **self._pending_sessions}
                self._pending_approvals = approvals + self._pending_approvals
                if self._pending_projects is None:
                    self._pending_projects = projects
            logger.warning("Mirror flush failed (%s); will retry", exc)
