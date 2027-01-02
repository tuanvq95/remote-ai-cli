"""Tests for M04 AgentCore: pipeline, idempotency, whitelist, recovery."""

from __future__ import annotations

from pathlib import Path

import pytest

from fakes import FUTURE, FakeTransport, remote_cmd
from remote_ai_cli.agent_core import AgentCore
from remote_ai_cli.claude_limits import Limit, LimitsError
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


def make_core(tmp_path: Path, commands: list) -> tuple[AgentCore, Database, FakeTransport]:
    cfg = AppConfig(
        host=HostConfig(id="h1", name="test"),
        polling=PollingConfig(),
        logging=LoggingConfig(),
        agent=AgentConfig(command_ttl_seconds=300),
    )
    transport = FakeTransport(commands)
    db = Database(tmp_path / "agent.sqlite")
    return AgentCore(cfg=cfg, transport=transport, db=db), db, transport


@pytest.fixture
def sheet_cmd():
    return remote_cmd("PING", {})


def test_poll_executes_new_command_once(tmp_path, sheet_cmd) -> None:
    core, db, _ = make_core(tmp_path, [sheet_cmd])
    assert core.poll_once() == 1
    row = db.one("SELECT status FROM commands WHERE command_id = 'cmd-1'")
    assert row["status"] == STATUS_DONE


def test_idempotency_same_command_twice(tmp_path, sheet_cmd) -> None:
    """Sheet still shows PENDING (mirror lag) — agent must not execute twice (E2E-14)."""
    core, db, _ = make_core(tmp_path, [sheet_cmd])
    assert core.poll_once() == 1
    assert core.poll_once() == 0  # second poll: already in local DB
    assert db.one("SELECT COUNT(*) AS c FROM commands")["c"] == 1


def test_execution_writes_event_and_flush_syncs(tmp_path, sheet_cmd) -> None:
    core, _db, transport = make_core(tmp_path, [sheet_cmd])
    core.poll_once()
    unsynced = core.event_repo.unsynced()
    assert len(unsynced) >= 1
    core.flush_output_once()
    assert len(transport.output) == 1  # one batch
    assert core.event_repo.unsynced() == []


def test_whitelist_blocks_unknown_project(tmp_path, sheet_cmd) -> None:
    core, db, _ = make_core(tmp_path, [sheet_cmd])
    sess = SessionRepository(db)
    sess.upsert("s-unknown", "h1", "proj-x", "claude")
    sheet_cmd.session_id = "s-unknown"
    assert core.poll_once() == 0
    row = db.one("SELECT status, error FROM commands WHERE command_id = 'cmd-1'")
    assert row["status"] == STATUS_FAILED
    assert "whitelist" in row["error"].lower() or "Unknown session" in row["error"]


def test_whitelist_allows_listed_project(tmp_path, sheet_cmd) -> None:
    core, db, _ = make_core(tmp_path, [sheet_cmd])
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
    core, db, _ = make_core(tmp_path, [])
    repo = CommandRepository(db)
    repo.upsert_from_sheet("crash-cmd", FUTURE, "h1", "", "SEND_PROMPT", {"prompt": "x"})
    assert repo.claim("crash-cmd", "h1") is True  # simulate crash after claim
    core._reconcile_boot()
    row = db.one("SELECT status, error FROM commands WHERE command_id = 'crash-cmd'")
    assert row["status"] == STATUS_FAILED
    assert "restarted" in row["error"]


def test_boot_recovery_fails_parked_waiting_commands(tmp_path) -> None:
    """A command parked on an approval must not resurrect after a crash (S1-4)."""
    core, db, _ = make_core(tmp_path, [])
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


def test_network_loss_does_not_kill_loop(tmp_path, sheet_cmd) -> None:
    core, _db, transport = make_core(tmp_path, [sheet_cmd])
    transport.offline = True
    assert core.poll_once() == 0  # no exception escapes
    core.heartbeat()


def test_limits_that_cannot_be_read_are_left_out(tmp_path) -> None:
    core, _db, transport = make_core(tmp_path, [])
    core.read_limits()  # Claude is not in use
    assert core._limits_thread is None

    def fail() -> list[Limit]:
        raise LimitsError("no plan")

    core.ask_limits = fail
    core.read_limits()
    core._limits_thread.join(5)
    assert transport.limits == []


def test_run_survives_network_loss_at_start(tmp_path) -> None:
    core, _db, transport = make_core(tmp_path, [])
    transport.offline = True
    core.stop()
    core.run()


def test_expired_command_is_refused(tmp_path) -> None:
    late = remote_cmd("PING", {}, command_id="late", age_seconds=301)
    core, db, transport = make_core(tmp_path, [late])
    assert core.poll_once() == 0
    assert db.query("SELECT * FROM events") == []
    assert transport.finished[0][:2] == ("late", STATUS_FAILED)
    assert "quá hạn" in transport.finished[0][2]
