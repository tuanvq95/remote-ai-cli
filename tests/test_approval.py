"""Tests for M11 approval workflow: ApprovalManager + AgentCore gating."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path

from remote_ai_cli.agent_core import AgentCore
from remote_ai_cli.approval_manager import (
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_PENDING,
    STATUS_TIMEOUT,
    ApprovalManager,
)
from remote_ai_cli.command_reader import Command
from remote_ai_cli.config import (
    AgentConfig,
    AppConfig,
    HostConfig,
    LoggingConfig,
    PollingConfig,
)
from remote_ai_cli.db import Database
from remote_ai_cli.providers.base import ProviderSession, ProviderStatus
from remote_ai_cli.repositories import STATUS_DONE, STATUS_FAILED
from remote_ai_cli.session_manager import SessionManager

FUTURE = "2999-01-01T00:00:00+00:00"
WORKDIR = "C:\\code\\proj-a"


class FakeSheets:
    def __init__(self) -> None:
        self.appended: list[tuple[str, list]] = []
        self.updates: list[dict] = []
        self.sheets: dict[str, list[list[str]]] = {}

    def read_sheet(self, sheet: str) -> list[list[str]]:
        return self.sheets.get(sheet, [])

    def append_rows(self, sheet: str, rows: list, **kwargs: object) -> None:
        self.appended.append((sheet, rows))

    def batch_update(self, data: list[dict], **kwargs: object) -> None:
        self.updates.extend(data)


class FakeReader:
    def __init__(self, commands: list[Command]) -> None:
        self.commands = commands

    def fetch_pending(self) -> list[Command]:
        return self.commands


class FakeProvider:
    name = "claude"

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.approvals: list[tuple[str, str, bool]] = []

    def start(self, session_id: str, cwd: str) -> ProviderSession:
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

    def resolve_approval(self, session: ProviderSession, approval_id: str, approve: bool) -> None:
        self.approvals.append((session.session_id, approval_id, approve))


def make_cfg(approve_actions: list[str] | None = None, timeout: int = 600) -> AppConfig:
    timeout = max(timeout, 10)  # AgentConfig enforces >= 10s
    return AppConfig(
        host=HostConfig(id="h1", name="test"),
        polling=PollingConfig(),
        logging=LoggingConfig(),
        agent=AgentConfig(
            command_ttl_seconds=300,
            approve_actions=approve_actions or [],
            approval_timeout_seconds=timeout,
        ),
        spreadsheet_id="x",
        credentials_path="x",
    )


def make_core(
    tmp_path: Path,
    commands: list[Command],
    cfg: AppConfig | None = None,
) -> tuple[AgentCore, Database, FakeSheets]:
    sheets = FakeSheets()
    db = Database(tmp_path / "agent.sqlite")
    from remote_ai_cli.transport import SheetsAPIAdapter

    core = AgentCore(
        cfg=cfg or make_cfg(),
        transport=SheetsAPIAdapter(  # type: ignore[arg-type]
            reader=FakeReader(commands), sheets=sheets
        ),
        db=db,
    )
    core.manager = SessionManager(
        cfg=core.cfg,
        db=db,
        providers={"claude": FakeProvider()},
        on_event=core.emit_event,
    )
    return core, db, sheets


def seed_project(db: Database) -> None:
    db.execute(
        "INSERT OR IGNORE INTO projects (project_id, host_id, name, working_dir, allowed)"
        " VALUES (?,?,?,?,?)",
        ("proj-a", "h1", "A", WORKDIR, 1),
    )


def sheet_cmd(
    action: str, payload: dict, command_id: str = "cmd-1", session_id: str = ""
) -> Command:
    return Command(
        command_id=command_id,
        created_at=FUTURE,
        host_id="h1",
        session_id=session_id,
        action=action,
        payload=payload,
        row_index=2,
    )


# --- ApprovalManager unit tests ------------------------------------------------


def test_approval_create_and_decide(tmp_path: Path) -> None:
    db = Database(tmp_path / "a.sqlite")
    am = ApprovalManager(db, host_id="h1")
    aid = am.create_request("s1", "cmd-1", "TERMINATE", "kill session")
    row = am.get(aid)
    assert row is not None
    assert row["status"] == STATUS_PENDING

    final = am.decide_from_sheet(aid, "APPROVED", decided_by="user-b")
    assert final == STATUS_APPROVED
    row = am.get(aid)
    assert row["decided_by"] == "user-b"
    # idempotent: second decide is a no-op
    assert am.decide_from_sheet(aid, "DENIED") is None
    assert am.get(aid)["status"] == STATUS_APPROVED


def test_approval_denied_aliases(tmp_path: Path) -> None:
    db = Database(tmp_path / "a.sqlite")
    am = ApprovalManager(db, host_id="h1")
    aid = am.create_request("s1", "c", "X", "")
    assert am.decide_from_sheet(aid, "denied") == STATUS_DENIED
    aid2 = am.create_request("s1", "c2", "X", "")
    assert am.decide_from_sheet(aid2, "REJECT") == STATUS_DENIED
    aid3 = am.create_request("s1", "c3", "X", "")
    assert am.decide_from_sheet(aid3, "maybe") is None


def test_approval_timeout_expiry(tmp_path: Path) -> None:
    db = Database(tmp_path / "a.sqlite")
    am = ApprovalManager(db, host_id="h1", timeout_seconds=0)
    aid = am.create_request("s1", "c", "X", "")
    time.sleep(0.01)
    timed_out = am.expire_timeouts()
    assert [r["approval_id"] for r in timed_out] == [aid]
    assert am.get(aid)["status"] == STATUS_TIMEOUT
    # no longer pending
    assert am.pending_for_command("c") is None


def test_pending_for_command(tmp_path: Path) -> None:
    db = Database(tmp_path / "a.sqlite")
    am = ApprovalManager(db, host_id="h1")
    aid = am.create_request("s1", "cmd-9", "TERMINATE", "")
    assert am.pending_for_command("cmd-9")["approval_id"] == aid
    am.decide_from_sheet(aid, "APPROVED")
    assert am.pending_for_command("cmd-9") is None


# --- AgentCore gating -----------------------------------------------------------


def test_sensitive_action_waits_and_denied_fails(tmp_path: Path) -> None:
    """E2E-16: DENIED approval -> command FAILED, action not executed."""
    cfg = make_cfg(approve_actions=["SEND_PROMPT"])
    core, db, _sheets = make_core(
        tmp_path, [sheet_cmd("SEND_PROMPT", {"prompt": "x"}, command_id="c-deny")], cfg
    )
    seed_project(db)
    provider = core.manager.providers["claude"]  # type: ignore[index]
    assert isinstance(provider, FakeProvider)

    # S1-4: the sensitive command parks (WAITING_APPROVAL) and poll_once
    # returns immediately — the loop is never blocked on an approval.
    assert core.poll_once() == 0
    parked = db.one("SELECT status FROM commands WHERE command_id = 'c-deny'")
    assert parked["status"] == "WAITING_APPROVAL"
    aid = db.one("SELECT approval_id FROM approvals WHERE status = 'PENDING'")["approval_id"]
    core.approvals.decide_from_sheet(aid, "DENIED")
    assert core.resume_pending_approvals() == 1
    assert not any(call[0] == "prompt" for call in provider.calls)
    row = db.one("SELECT status, error FROM commands WHERE command_id = 'c-deny'")
    assert row is not None
    assert row["status"] == STATUS_FAILED
    assert "DENIED" in row["error"] or "not executed" in row["error"]


def test_sensitive_action_approved_executes(tmp_path: Path) -> None:
    cfg = make_cfg(approve_actions=["SEND_PROMPT"])
    core, db, _sheets = make_core(
        tmp_path, [sheet_cmd("SEND_PROMPT", {"prompt": "hi"}, command_id="c-ok")], cfg
    )
    seed_project(db)
    # Create a live session for the command to target (fixed id via payload).
    sid = core.manager.create(  # type: ignore[union-attr]
        "proj-a", "claude", payload={"session_id": "s-fixed"}
    )
    assert sid == "s-fixed"
    # Point the pending command at that session before the poll picks it up.
    core.transport.reader.commands[0].session_id = "s-fixed"  # type: ignore[attr-defined,union-attr]
    provider = core.manager.providers["claude"]  # type: ignore[index]
    assert isinstance(provider, FakeProvider)

    # S1-4: park first (non-blocking), approve, then resume on the next tick.
    assert core.poll_once() == 0
    parked = db.one("SELECT status FROM commands WHERE command_id = 'c-ok'")
    assert parked["status"] == "WAITING_APPROVAL"
    aid = db.one("SELECT approval_id FROM approvals WHERE status = 'PENDING'")["approval_id"]
    core.approvals.decide_from_sheet(aid, "APPROVED")
    assert core.resume_pending_approvals() == 1
    row = db.one("SELECT status FROM commands WHERE command_id = 'c-ok'")
    assert row is not None and row["status"] == STATUS_DONE
    assert any(call[0] == "prompt" for call in provider.calls)


def test_non_sensitive_action_needs_no_approval(tmp_path: Path) -> None:
    cfg = make_cfg(approve_actions=["TERMINATE"])
    core, db, _sheets = make_core(tmp_path, [sheet_cmd("PING", {})], cfg)
    assert core.poll_once() == 1
    assert db.one("SELECT COUNT(*) AS c FROM approvals")["c"] == 0


def test_approve_command_action_updates_approval(tmp_path: Path) -> None:
    """APPROVE command from machine B decides a pending command-level approval."""
    cfg = make_cfg(approve_actions=["TERMINATE"])
    core, db, _sheets = make_core(tmp_path, [], cfg)
    aid = core.approvals.create_request("s1", "cmd-x", "TERMINATE", "detail")

    # Machine B sends APPROVE with approval_id in payload.
    from remote_ai_cli.repositories import CommandRepository

    repo = CommandRepository(db)
    assert repo.upsert_from_sheet(
        "cmd-appr", FUTURE, "h1", "s1", "APPROVE", {"approval_id": aid}, sheet_row=3
    )
    assert core.execute_command("cmd-appr") is True
    row = core.approvals.get(aid)
    assert row is not None and row["status"] == STATUS_APPROVED


def test_deny_command_action(tmp_path: Path) -> None:
    cfg = make_cfg(approve_actions=["TERMINATE"])
    core, db, _sheets = make_core(tmp_path, [], cfg)
    aid = core.approvals.create_request("s1", "cmd-y", "TERMINATE", "detail")
    from remote_ai_cli.repositories import CommandRepository

    repo = CommandRepository(db)
    repo.upsert_from_sheet("cmd-d", FUTURE, "h1", "s1", "DENY", {"approval_id": aid})
    assert core.execute_command("cmd-d") is True
    assert core.approvals.get(aid)["status"] == STATUS_DENIED


def test_approve_unknown_approval_fails(tmp_path: Path) -> None:
    core, db, _ = make_core(tmp_path, [], make_cfg(approve_actions=["TERMINATE"]))
    from remote_ai_cli.repositories import CommandRepository

    repo = CommandRepository(db)
    repo.upsert_from_sheet("cmd-z", FUTURE, "h1", "", "APPROVE", {"approval_id": "apr-ghost"})
    assert core.execute_command("cmd-z") is False
    row = db.one("SELECT status, error FROM commands WHERE command_id='cmd-z'")
    assert row is not None and row["status"] == STATUS_FAILED
    assert "not pending" in row["error"]


def test_approve_missing_approval_id_fails(tmp_path: Path) -> None:
    core, db, _ = make_core(tmp_path, [], make_cfg())
    from remote_ai_cli.repositories import CommandRepository

    repo = CommandRepository(db)
    repo.upsert_from_sheet("cmd-q", FUTURE, "h1", "", "APPROVE", {})
    assert core.execute_command("cmd-q") is False


def test_poll_approvals_pulls_sheet_decisions(tmp_path: Path) -> None:
    """Machine B edits the APPROVALS sheet directly — agent reconciles."""
    core, _db, sheets = make_core(tmp_path, [], make_cfg(approve_actions=["TERMINATE"]))
    aid = core.approvals.create_request("s1", "c", "TERMINATE", "")
    # Sheet row as machine B would write it: status column H (index 7), decided_by I.
    sheets.sheets["APPROVALS"] = [
        [
            "approval_id",
            "created_at",
            "host_id",
            "session_id",
            "command_id",
            "action",
            "detail",
            "status",
            "decided_by",
            "decided_at",
        ],
        [
            aid,
            "2026-01-01T00:00:00+00:00",
            "h1",
            "s1",
            "c",
            "TERMINATE",
            "",
            "APPROVED",
            "user-b",
            "",
        ],
    ]
    assert core.poll_approval_sheet() == 1
    assert core.approvals.get(aid)["status"] == STATUS_APPROVED


def test_boot_expires_pending_approvals(tmp_path: Path) -> None:
    cfg = make_cfg(approve_actions=["TERMINATE"], timeout=10)
    core, db, _ = make_core(tmp_path, [], cfg)
    db.execute(
        """INSERT INTO approvals (approval_id, created_at, host_id, session_id,
                                  command_id, action, detail, status)
           VALUES ('apr-old', ?, 'h1', 's1', 'c', 'TERMINATE', '', 'PENDING')""",
        (datetime.fromtimestamp(time.time() - 100, tz=UTC).isoformat(),),
    )
    core._reconcile_boot()
    assert core.approvals.get("apr-old")["status"] == STATUS_TIMEOUT
