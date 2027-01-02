"""Transport interface (S1-1): everything AgentCore needs from the outside
world. Implemented by AppsScriptTransport; tests use an in-memory fake."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class RemoteCommand:
    """One pending command as seen by the agent."""

    command_id: str
    created_at: str
    host_id: str
    session_id: str
    action: str
    payload: dict[str, Any] = field(default_factory=dict)
    # Transport-specific handle used for status mirroring.
    ref: Any = None
    # How long it has been waiting, by the remote clock.
    age_seconds: float = 0.0


class Transport(Protocol):
    """Agent <-> remote store contract."""

    # Pending IDs from the last successful command poll, when provided by the Sheet.
    pending_approval_ids: tuple[str, ...] | None

    # --- commands ---------------------------------------------------------------

    def fetch_commands(self) -> list[RemoteCommand]:
        """Pending commands for this host (order: oldest first)."""
        ...

    def mark_claimed(self, ref: Any) -> None:
        """Best-effort: a command was claimed by this agent."""
        ...

    def mark_finished(self, ref: Any, status: str, error: str = "") -> None:
        """Best-effort: terminal command status."""
        ...

    # --- output -------------------------------------------------------------------

    def append_output(self, rows: list[list[Any]]) -> None:
        """Append output event rows (batch). Raises on failure (kept for retry)."""
        ...

    # --- mirrors (all best-effort; never raise into the core) ---------------------

    def mirror_host(self, row: list[Any]) -> None:
        """Upsert the host heartbeat row."""
        ...

    def mirror_session(self, session_id: str, row: dict[str, Any]) -> None:
        """Upsert one session's status row."""
        ...

    def mirror_approval_new(self, row: dict[str, Any]) -> None:
        """Append a new approval row."""
        ...

    def mirror_approval_decided(self, approval_id: str, status: str, decided_by: str) -> None:
        """Update an approval decision."""
        ...

    def mirror_projects(self, projects: list[dict[str, str]]) -> None:
        """Replace the sheet's project list (ids and names, never paths)."""
        ...

    def mirror_limits(self, limits: list[dict[str, Any]]) -> None:
        """How much of the Claude plan is used. Travels with the next heartbeat."""
        ...

    def flush_pending(self, send_output: Callable[[], bool] | None = None) -> None:
        """Ship queued mirrors in one request; keep them for later on failure.

        `send_output` runs first when there is something to ship. If it returns
        False the mirrors wait too: the client stops asking once a command is
        done, so the answer must be there before the status."""
        ...

    # --- housekeeping ---------------------------------------------------------------

    def health_check(self) -> bool: ...

    def purge_output_rows(self, cutoff_iso: str) -> None:
        """Remove output rows older than the retention cutoff."""
        ...
