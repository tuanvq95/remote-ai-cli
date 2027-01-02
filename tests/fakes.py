"""In-memory Transport shared by the agent tests."""

from __future__ import annotations

from typing import Any

from remote_ai_cli.transport import RemoteCommand

FUTURE = "2999-01-01T00:00:00+00:00"


def remote_cmd(
    action: str,
    payload: dict[str, Any],
    session_id: str = "",
    command_id: str = "cmd-1",
    age_seconds: float = 0.0,
) -> RemoteCommand:
    return RemoteCommand(
        command_id=command_id,
        created_at=FUTURE,
        host_id="h1",
        session_id=session_id,
        action=action,
        payload=payload,
        ref=command_id,
        age_seconds=age_seconds,
    )


class FakeTransport:
    """Keeps offering `commands`, as the sheet does until it sees a status."""

    def __init__(self, commands: list[RemoteCommand] | None = None) -> None:
        self.commands = commands if commands is not None else []
        self.pending_approval_ids: tuple[str, ...] | None = None
        self.offline = False
        self.output: list[list[list[Any]]] = []
        self.finished: list[tuple[Any, str, str]] = []
        self.purges = 0
        self.limits: list[dict[str, Any]] = []

    def _check(self) -> None:
        if self.offline:
            raise ConnectionError("network down")

    def fetch_commands(self) -> list[RemoteCommand]:
        self._check()
        return self.commands

    def mark_claimed(self, ref: Any) -> None:
        pass

    def mark_finished(self, ref: Any, status: str, error: str = "") -> None:
        self.finished.append((ref, status, error))

    def append_output(self, rows: list[list[Any]]) -> None:
        self._check()
        self.output.append(rows)

    def mirror_host(self, row: list[Any]) -> None:
        self._check()

    def mirror_session(self, session_id: str, row: dict[str, Any]) -> None:
        pass

    def mirror_approval_new(self, row: dict[str, Any]) -> None:
        pass

    def mirror_approval_decided(self, approval_id: str, status: str, decided_by: str) -> None:
        pass

    def mirror_projects(self, projects: list[dict[str, str]]) -> None:
        pass

    def mirror_limits(self, limits: list[dict[str, Any]]) -> None:
        self.limits = limits

    def flush_pending(self, send_output: Any = None) -> None:
        pass

    def health_check(self) -> bool:
        return not self.offline

    def purge_output_rows(self, cutoff_iso: str) -> None:
        self.purges += 1
