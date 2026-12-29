"""Tests for M04 AgentCore: pipeline, idempotency, whitelist, recovery."""

from __future__ import annotations

from pathlib import Path

import pytest

from remote_ai_cli.agent_core import AgentCore
from remote_ai_cli.command_reader import Command
from remote_ai_cli.config import (
    AgentConfig,
    AppConfig,
    HostConfig,
    LoggingConfig,
    PollingConfig,
)
from remote_ai_cli.db import Database
from remote_ai_cli.repositories import (
    STATUS_DONE,
    STATUS_FAILED,
    CommandRepository,
    SessionRepository,
)
from remote_ai_cli.transport import SheetsAPIAdapter

FUTURE = "2999-01-01T00:00:00+00:00"


class FakeSheets:
    """Records writes; read_sheet returns empty by default."""

    def __init__(self) -> None:
        self.appended: list[tuple[str, list]] = []
        self.updates: list[dict] = []
        self.hosts_rows: list[list[str]] = []

    def read_sheet(self, sheet: str) -> list[list[str]]:
        if sheet == "HOSTS":
            return self.hosts_rows
        return []

    def append_rows(self, sheet: str, rows: list, **kwargs: object) -> None:
        self.appended.append((sheet, rows))

    def batch_update(self, data: list[dict], **kwargs: object) -> None:
        self.updates.extend(data)


class FakeReader:
    """Yields preloaded sheet-style commands."""

    def __init__(self, commands: list) -> None:
        self.commands = commands
        self.fetched = 0

    def fetch_pending(self):
        self.fetched += 1
        return self.commands


def make_transport(reader: FakeReader, sheets: FakeSheets) -> SheetsAPIAdapter:
    return SheetsAPIAdapter(reader=reader, sheets=sheets)  # type: ignore[arg-type]


def make_core(tmp_path: Path, reader: FakeReader) -> tuple[AgentCore, Database, FakeSheets]:
    cfg = AppConfig(
        host=HostConfig(id="h1", name="test"),
        polling=PollingConfig(),
        logging=LoggingConfig(),
        agent=AgentConfig(command_ttl_seconds=300),
        spreadsheet_id="x",
        credentials_path="x",
    )
    sheets = FakeSheets()
    db = Database(tmp_path / "agent.sqlite")
    core = AgentCore(
        cfg=cfg,
        transport=make_transport(reader, sheets),
        db=db,
    )
    emitted: list[tuple[str, str, str]] = []
    core._sink = lambda sid, stream, text: emitted.append((sid, stream, text))
    core.emitted = emitted  # type: ignore[attr-defined]
    return core, db, sheets


@pytest.fixture
def sheet_cmd():
    return Command(
        command_id="cmd-1",
        created_at=FUTURE,
        host_id="h1",
        session_id="",
        action="PING",
        payload={},
        row_index=2,
    )


def test_poll_executes_new_command_once(tmp_path, sheet_cmd) -> None:
    reader = FakeReader([sheet_cmd])
    core, db, _ = make_core(tmp_path, reader)
    assert core.poll_once() == 1
    row = db.one("SELECT status FROM commands WHERE command_id = 'cmd-1'")
    assert row["status"] == STATUS_DONE


def test_idempotency_same_command_twice(tmp_path, sheet_cmd) -> None:
    """Sheet still shows PENDING (mirror lag) — agent must not execute twice (E2E-14)."""
    reader = FakeReader([sheet_cmd])
    core, db, _ = make_core(tmp_path, reader)
    assert core.poll_once() == 1
    assert core.poll_once() == 0  # second poll: already in local DB
    assert db.one("SELECT COUNT(*) AS c FROM commands")["c"] == 1


def test_execution_writes_event_and_flush_syncs(tmp_path, sheet_cmd) -> None:
    reader = FakeReader([sheet_cmd])
    core, _db, sheets = make_core(tmp_path, reader)
    core.poll_once()
    unsynced = core.event_repo.unsynced()
    assert len(unsynced) >= 1
    core.flush_output_once()
    # Events appended to OUTPUT sheet in one batch
    output_appends = [a for a in sheets.appended if a[0] == "OUTPUT"]
    assert len(output_appends) == 1
    assert core.event_repo.unsynced() == []


def test_whitelist_blocks_unknown_project(tmp_path, sheet_cmd) -> None:
    reader = FakeReader([sheet_cmd])
    core, db, _ = make_core(tmp_path, reader)
    sess = SessionRepository(db)
    sess.upsert("s-unknown", "h1", "proj-x", "claude")
    sheet_cmd.session_id = "s-unknown"
    assert core.poll_once() == 0
    row = db.one("SELECT status, error FROM commands WHERE command_id = 'cmd-1'")
    assert row["status"] == STATUS_FAILED
    assert "whitelist" in row["error"].lower() or "Unknown session" in row["error"]


def test_whitelist_allows_listed_project(tmp_path, sheet_cmd) -> None:
    reader = FakeReader([sheet_cmd])
    core, db, _ = make_core(tmp_path, reader)
    sess = SessionRepository(db)
    sess.upsert("s-ok", "h1", "proj-a", "claude")
    db.execute(
        "INSERT INTO projects (project_id, host_id, name, working_dir, allowed) VALUES (?,?,?,?,?)",
        ("proj-a", "h1", "A", "C:\\code", 1),
    )
    sheet_cmd.session_id = "s-ok"
    assert core.poll_once() == 1
    row = db.one("SELECT status FROM commands WHERE command_id = 'cmd-1'")
    assert row["status"] == STATUS_DONE


def test_boot_recovery_marks_claimed_failed(tmp_path) -> None:
    reader = FakeReader([])
    core, db, _ = make_core(tmp_path, reader)
    repo = CommandRepository(db)
    repo.upsert_from_sheet("crash-cmd", FUTURE, "h1", "", "SEND_PROMPT", {"prompt": "x"})
    assert repo.claim("crash-cmd", "h1") is True  # simulate crash after claim
    core._reconcile_boot()
    row = db.one("SELECT status, error FROM commands WHERE command_id = 'crash-cmd'")
    assert row["status"] == STATUS_FAILED
    assert "restarted" in row["error"]


def test_boot_recovery_fails_parked_waiting_commands(tmp_path) -> None:
    """A command parked on an approval must not resurrect after a crash (S1-4)."""
    reader = FakeReader([])
    core, db, _ = make_core(tmp_path, reader)
    db.execute(
        """INSERT INTO commands (command_id, created_at, host_id, session_id, action,
                                 payload, status, waiting_approval)
           VALUES ('parked-c', ?, 'h1', '', 'SEND_PROMPT', '{}', 'WAITING_APPROVAL', 'apr-x')""",
        (FUTURE,),
    )
    core._reconcile_boot()
    row = db.one("SELECT status, error FROM commands WHERE command_id = 'parked-c'")
    assert row["status"] == STATUS_FAILED
    assert "restarted" in row["error"]


def test_sheets_api_failure_does_not_kill_loop(tmp_path) -> None:
    class ExplodingReader(FakeReader):
        def fetch_pending(self):
            raise ConnectionError("network down")

    reader = ExplodingReader([])
    core, _db, _sheets = make_core(tmp_path, reader)
    assert core.poll_once() == 0  # no exception escapes


def test_transport_mirror_failures_do_not_kill_core(tmp_path, sheet_cmd) -> None:
    """All mirrors are best-effort: exploding sheets must not fail commands."""

    class ExplodingSheets(FakeSheets):
        def read_sheet(self, sheet):
            raise ConnectionError("network down")

        def append_rows(self, sheet, rows, **kw):
            raise ConnectionError("network down")

        def batch_update(self, data, **kw):
            raise ConnectionError("network down")

    reader = FakeReader([sheet_cmd])
    db = Database(tmp_path / "agent.sqlite")
    cfg = AppConfig(
        host=HostConfig(id="h1", name="test"),
        polling=PollingConfig(),
        logging=LoggingConfig(),
        agent=AgentConfig(command_ttl_seconds=300),
        spreadsheet_id="x",
        credentials_path="x",
    )
    core = AgentCore(cfg=cfg, transport=make_transport(reader, ExplodingSheets()), db=db)
    assert core.poll_once() == 1  # command still completes; mirrors are best-effort
