"""Tests for Sprint 4: AgentCore dispatches actions to SessionManager (M06/M08)."""

from __future__ import annotations

from pathlib import Path

from fakes import FUTURE, FakeTransport, remote_cmd
from remote_ai_cli.agent_core import AgentCore
from remote_ai_cli.config import (
    AgentConfig,
    AppConfig,
    ClaudeConfig,
    HostConfig,
    LoggingConfig,
    PollingConfig,
)
from remote_ai_cli.db import Database
from remote_ai_cli.providers.base import ProviderSession, ProviderStatus
from remote_ai_cli.repositories import STATUS_DONE, STATUS_FAILED
from remote_ai_cli.session_manager import SessionManager
from remote_ai_cli.transport import RemoteCommand

WORKDIR = "C:\\code\\proj-a"


class FakeProvider:
    name = "claude"

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def start(self, session_id: str, cwd: str) -> ProviderSession:
        self.calls.append(("start", session_id))
        h = ProviderSession(session_id, self.name, cwd)
        h.status = ProviderStatus.IDLE
        return h

    def send_prompt(self, session: ProviderSession, prompt: str) -> None:
        self.calls.append(("prompt", prompt))

    def interrupt(self, session: ProviderSession) -> None:
        self.calls.append(("interrupt", session.session_id))

    def close(self, session: ProviderSession) -> None:
        self.calls.append(("close", session.session_id))

    def on_event(self, session: ProviderSession, callback: object) -> None:
        pass


def make_core(
    tmp_path: Path, commands: list[RemoteCommand], provider: FakeProvider
) -> tuple[AgentCore, Database, FakeProvider]:
    cfg = AppConfig(
        host=HostConfig(id="h1", name="test"),
        polling=PollingConfig(),
        logging=LoggingConfig(),
        agent=AgentConfig(command_ttl_seconds=300, claude=ClaudeConfig()),
    )
    db = Database(tmp_path / "agent.sqlite")
    core = AgentCore(
        cfg=cfg,
        transport=FakeTransport(commands),
        db=db,
    )
    emitted: list[tuple[str, str, str]] = []
    core._sink = lambda sid, stream, text: emitted.append((sid, stream, text))
    core.manager = SessionManager(
        cfg=cfg,
        db=db,
        providers={"claude": provider},
        on_event=core.emit_event,
    )
    return core, db, provider


def seed_project(db: Database) -> None:
    db.execute(
        "INSERT OR IGNORE INTO projects (project_id, host_id, name, working_dir, allowed)"
        " VALUES (?,?,?,?,?)",
        ("proj-a", "h1", "A", WORKDIR, 1),
    )


def make_core_with_project(tmp_path: Path, commands: list[RemoteCommand], provider: FakeProvider):
    """Same as make_core but the project whitelist row exists in the core's DB."""
    core, db, prov = make_core(tmp_path, commands, provider)
    seed_project(db)
    return core, db, prov


def test_ping_still_works(tmp_path) -> None:
    core, db, _ = make_core(tmp_path, [remote_cmd("PING", {})], FakeProvider())
    assert core.poll_once() == 1
    row = db.one("SELECT status FROM commands WHERE command_id='cmd-1'")
    assert row["status"] == STATUS_DONE


def test_create_session_command(tmp_path) -> None:
    provider = FakeProvider()
    c = remote_cmd("CREATE_SESSION", {"provider": "claude", "project_id": "proj-a"})
    core, db, prov = make_core_with_project(tmp_path, [c], provider)
    assert core.poll_once() == 1
    sess = db.one("SELECT * FROM sessions WHERE provider='claude'")
    assert sess is not None
    assert sess["status"] in ("IDLE", "CREATING")
    assert any(call[0] == "start" for call in prov.calls)
    # session id echoed back through the event stream
    events = db.query("SELECT chunk FROM events")
    assert any("Đã tạo session" in e["chunk"] for e in events)


def test_send_prompt_command_routes_to_session(tmp_path) -> None:
    """Two commands in one poll: create then prompt (E2E-04 -> E2E-07)."""
    provider = FakeProvider()
    c_create = remote_cmd("CREATE_SESSION", {"provider": "claude", "project_id": "proj-a"})
    core, db, prov = make_core_with_project(tmp_path, [c_create], provider)
    assert core.poll_once() == 1
    sid = db.one("SELECT session_id FROM sessions")["session_id"]

    # Same core, second poll with a new prompt command bound to that session.
    core.transport.commands = [  # type: ignore[attr-defined,union-attr]
        remote_cmd("SEND_PROMPT", {"prompt": "hello"}, session_id=sid, command_id="cmd-2")
    ]
    assert core.poll_once() == 1
    assert ("prompt", "hello") in prov.calls


def test_unknown_action_fails(tmp_path) -> None:
    core, db, _ = make_core(tmp_path, [remote_cmd("LAUNCH_MISSILES", {})], FakeProvider())
    assert core.poll_once() == 0  # command claimed but execution failed
    row = db.one("SELECT status, error FROM commands WHERE command_id='cmd-1'")
    assert row["status"] == STATUS_FAILED
    assert "Unknown action" in row["error"]


def test_send_prompt_to_unknown_session_fails(tmp_path) -> None:
    core, db, _ = make_core(
        tmp_path,
        [remote_cmd("SEND_PROMPT", {"prompt": "x"}, session_id="ghost")],
        FakeProvider(),
    )
    core.poll_once()
    row = db.one("SELECT status, error FROM commands WHERE command_id='cmd-1'")
    assert row["status"] == STATUS_FAILED
    assert "Unknown session" in row["error"]


def test_ping_with_no_manager_fails(tmp_path) -> None:
    """PING must not need the manager; other actions must error clearly."""
    cfg = AppConfig(
        host=HostConfig(id="h1", name="t"),
        polling=PollingConfig(),
        logging=LoggingConfig(),
        agent=AgentConfig(claude=ClaudeConfig()),
    )
    db = Database(tmp_path / "a.sqlite")
    core = AgentCore(
        cfg=cfg,
        transport=FakeTransport([]),
        db=db,
    )
    assert core.manager is None
    from remote_ai_cli.repositories import CommandRepository

    repo = CommandRepository(db)
    assert repo.upsert_from_sheet("c9", FUTURE, "h1", "", "SEND_PROMPT", {"prompt": "x"})
    # No manager: action errors clearly; execute_command swallows it into FAILED.
    assert core.execute_command("c9") is False
    row = db.one("SELECT status, error FROM commands WHERE command_id='c9'")
    assert row["status"] == STATUS_FAILED
    assert "SessionManager not configured" in row["error"]
