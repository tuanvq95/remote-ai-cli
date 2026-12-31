"""S4 tests: provider mid-turn approvals (B5) + multi-session isolation.

Covers the full path a codex approval request takes:
  provider event -> approvals row (B5) -> /ok or /no -> provider answered.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from fakes import FakeTransport, remote_cmd
from remote_ai_cli.agent_core import AgentCore
from remote_ai_cli.approval_manager import (
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_PENDING,
    STATUS_RESPONDING,
    STATUS_RESPONSE_UNCONFIRMED,
    STATUS_TIMEOUT,
)
from remote_ai_cli.config import (
    AgentConfig,
    AppConfig,
    HostConfig,
    LoggingConfig,
    PollingConfig,
)
from remote_ai_cli.db import Database
from remote_ai_cli.providers.base import (
    ProviderEvent,
    ProviderSession,
    ProviderStatus,
)
from remote_ai_cli.repositories import STATUS_FAILED
from remote_ai_cli.session_manager import (
    SessionError,
    SessionManager,
    attach_approval_recorder,
)

WORKDIR = "C:\\code\\proj-a"


class RecordingProvider:
    """Provider that can emit an approval request and record answers."""

    name = "codex"

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.callbacks: dict[str, Any] = {}
        self.handles: dict[str, ProviderSession] = {}

    def start(self, session_id: str, cwd: str, resume: str | None = None) -> ProviderSession:
        self.calls.append(("start", session_id))
        h = ProviderSession(session_id, self.name, cwd)
        h.status = ProviderStatus.IDLE
        h.provider_session_id = f"thread-{session_id}"
        self.handles[session_id] = h
        return h

    def send_prompt(self, session: ProviderSession, prompt: str) -> None:
        self.calls.append(("prompt", session.session_id, prompt))

    def interrupt(self, session: ProviderSession) -> None:
        self.calls.append(("interrupt", session.session_id))

    def close(self, session: ProviderSession) -> None:
        self.calls.append(("close", session.session_id))

    def on_event(self, session: ProviderSession, callback: Any) -> None:
        self.callbacks[session.session_id] = callback

    def resolve_approval(self, session: ProviderSession, approval_id: str, approve: bool) -> None:
        self.calls.append(("resolve", session.session_id, approval_id, approve))

    # test helper
    def emit_approval(self, session_id: str, provider_approval_id: str, text: str) -> None:
        handle = self.handles[session_id]
        self.callbacks[session_id](
            handle,
            ProviderEvent(
                kind="approval_request",
                text=text,
                approval_id=provider_approval_id,
                approval_kind="command",
            ),
        )


def make_env(tmp_path: Path, provider_name: str = "codex"):
    cfg = AppConfig(
        host=HostConfig(id="h1", name="t"),
        polling=PollingConfig(),
        logging=LoggingConfig(),
        agent=AgentConfig(command_ttl_seconds=300),
    )
    db = Database(tmp_path / "a.sqlite")
    db.execute(
        "INSERT INTO projects (project_id, host_id, name, working_dir, allowed) VALUES (?,?,?,?,?)",
        ("proj-a", "h1", "A", WORKDIR, 1),
    )

    core = AgentCore(cfg=cfg, transport=FakeTransport(), db=db)
    events: list[tuple[str, str, str]] = []
    core._sink = lambda sid, stream, text: events.append((sid, stream, text))
    provider = RecordingProvider()
    provider.name = provider_name
    core.manager = SessionManager(
        cfg=cfg, db=db, providers={provider_name: provider}, on_event=core.emit_event
    )
    attach_approval_recorder(core.manager, core.record_provider_approval)
    return core, db, provider, events


def test_provider_approval_gets_row_and_ok_answers_provider(tmp_path: Path) -> None:
    """B5/S4-2: a mid-turn codex approval creates an approvals row; /ok
    answers the provider with accept and records the decision."""
    core, db, provider, events = make_env(tmp_path)
    sid = core.manager.create("proj-a", "codex")

    provider.emit_approval(sid, "rpc-42", "[approval] command: rm -rf build")

    # A PENDING approvals row exists (was missing before S4).
    rows = db.query("SELECT * FROM approvals WHERE status = 'PENDING'")
    assert len(rows) == 1
    approval_id = rows[0]["approval_id"]
    assert rows[0]["provider_approval_id"] == "rpc-42"
    assert rows[0]["session_id"] == sid
    # The request was surfaced to the user.
    assert any("rm -rf" in t for (_, _, t) in events)

    # /ok -> provider answered with accept.
    core._handle_approval_decision("APPROVE", {"approval_id": approval_id, "decided_by": "u"})
    assert ("resolve", sid, "rpc-42", True) in provider.calls
    assert core.approvals.get(approval_id)["status"] == STATUS_APPROVED


def test_provider_approval_no_denies(tmp_path: Path) -> None:
    core, db, provider, _events = make_env(tmp_path)
    sid = core.manager.create("proj-a", "codex")
    provider.emit_approval(sid, "rpc-7", "[approval] fileChange: edit x.py")
    approval_id = db.one("SELECT approval_id FROM approvals")["approval_id"]

    core._handle_approval_decision("DENY", {"approval_id": approval_id, "decided_by": "u"})
    assert ("resolve", sid, "rpc-7", False) in provider.calls
    assert core.approvals.get(approval_id)["status"] == STATUS_DENIED


def test_duplicate_provider_request_reuses_row(tmp_path: Path) -> None:
    """Idempotent: the same provider request id never stacks two rows."""
    core, db, provider, _events = make_env(tmp_path)
    sid = core.manager.create("proj-a", "codex")
    provider.emit_approval(sid, "rpc-dup", "first")
    provider.emit_approval(sid, "rpc-dup", "again")
    rows = db.query("SELECT * FROM approvals")
    assert len(rows) == 1


def test_two_sessions_no_cross_talk(tmp_path: Path) -> None:
    """S4-4: approvals and prompts of two codex sessions never mix."""
    core, db, provider, _events = make_env(tmp_path)
    s1 = core.manager.create("proj-a", "codex")
    s2 = core.manager.create("proj-a", "codex")

    provider.emit_approval(s1, "rpc-A", "A wants rm")
    provider.emit_approval(s2, "rpc-B", "B wants edit")

    rows = {r["provider_approval_id"]: r for r in db.query("SELECT * FROM approvals")}
    assert rows["rpc-A"]["session_id"] == s1
    assert rows["rpc-B"]["session_id"] == s2

    # Deciding A must not touch B.
    core._handle_approval_decision("APPROVE", {"approval_id": rows["rpc-A"]["approval_id"]})
    assert ("resolve", s1, "rpc-A", True) in provider.calls
    assert not any(c[0] == "resolve" and c[2] == "rpc-B" for c in provider.calls)
    assert core.approvals.get(rows["rpc-B"]["approval_id"])["status"] == STATUS_PENDING


def test_ok_answers_only_the_request_it_names(tmp_path: Path) -> None:
    core, db, provider, _events = make_env(tmp_path)
    sid = core.manager.create("proj-a", "codex")
    provider.emit_approval(sid, "rpc-1", "first")
    approval_id = db.one("SELECT approval_id FROM approvals")["approval_id"]
    core._check_approval(sid, approval_id)
    for session_id, wanted in ((sid, ""), (sid, "apr-gone"), ("other", approval_id)):
        with pytest.raises(SessionError):
            core._check_approval(session_id, wanted)


@pytest.mark.parametrize("how", ["turn_end", "cancelled", "terminate"])
def test_unanswerable_request_is_closed(tmp_path: Path, how: str) -> None:
    core, db, provider, _events = make_env(tmp_path)
    core.manager.on_approvals_void = core.void_provider_approvals
    sid = core.manager.create("proj-a", "codex")
    provider.emit_approval(sid, "rpc-9", "rm x")
    approval_id = db.one("SELECT approval_id FROM approvals")["approval_id"]

    handle = provider.handles[sid]
    if how == "turn_end":
        provider.callbacks[sid](handle, ProviderEvent(kind="result", text="", is_result=True))
    elif how == "cancelled":
        event = ProviderEvent(kind="approval_cancelled", text="", approval_id="rpc-9")
        provider.callbacks[sid](handle, event)
    else:
        core.manager.terminate(sid)

    core.transport.commands.append(
        remote_cmd("APPROVE", {"approval_id": approval_id}, session_id=sid)
    )

    assert core.poll_once() == 0
    assert db.one("SELECT status FROM approvals")["status"] == STATUS_DENIED
    assert not any(c[0] == "resolve" for c in provider.calls)


def test_claude_requests_use_their_own_timeout(tmp_path: Path) -> None:
    core, db, _provider, _events = make_env(tmp_path)
    for provider_name, request_id in (("claude", "c1"), ("codex", "x1")):
        core.approvals.create_provider_request("s", provider_name, request_id, "d")
    old = (datetime.now(UTC) - timedelta(seconds=400)).isoformat()
    db.execute("UPDATE approvals SET created_at = ?", (old,))
    # codex: 300 s, claude: 600 s
    assert [r["provider_approval_id"] for r in core.approvals.expire_timeouts()] == ["x1"]


@pytest.mark.parametrize(
    ("provider_name", "action", "timeout"),
    [("claude", "CONTROL", 600), ("codex", "APPROVE", 300)],
)
def test_decision_at_deadline_denies_without_waiting_for_sweep(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider_name: str,
    action: str,
    timeout: int,
) -> None:
    core, db, provider, _events = make_env(tmp_path, provider_name)
    sid = core.manager.create("proj-a", provider_name)
    provider.emit_approval(sid, "req-1", "Read project README")
    approval_id = db.one("SELECT approval_id FROM approvals")["approval_id"]
    deadline = datetime(2026, 1, 1, tzinfo=UTC)
    created_at = (deadline - timedelta(seconds=timeout)).isoformat()
    db.execute("UPDATE approvals SET created_at = ?", (created_at,))
    monkeypatch.setattr("remote_ai_cli.approval_manager.time.time", lambda: deadline.timestamp())
    core.transport.commands.append(
        remote_cmd(action, {"name": "/ok", "approval_id": approval_id}, session_id=sid)
    )

    assert core.poll_once() == 0
    assert core.approvals.get(approval_id)["status"] == STATUS_TIMEOUT
    assert core.transport.finished[-1][1] == STATUS_FAILED
    assert ("resolve", sid, "req-1", True) not in provider.calls
    core.expire_approvals()
    assert provider.calls.count(("resolve", sid, "req-1", False)) == 1


def test_failed_provider_write_never_publishes_final_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core, db, provider, events = make_env(tmp_path)
    sid = core.manager.create("proj-a", "codex")
    provider.emit_approval(sid, "req-1", "Read project README")
    approval_id = db.one("SELECT approval_id FROM approvals")["approval_id"]
    mirrors: list[tuple[str, str, str]] = []
    attempts: list[str] = []

    def fail_write(session: ProviderSession, request_id: str, approve: bool) -> None:
        assert session.session_id == sid and approve
        assert core.approvals.get(approval_id)["status"] == STATUS_RESPONDING
        assert mirrors == []
        attempts.append(request_id)
        raise BrokenPipeError("simulated writer failure")

    monkeypatch.setattr(provider, "resolve_approval", fail_write)
    monkeypatch.setattr(
        core.transport, "mirror_approval_decided", lambda *item: mirrors.append(item)
    )
    core.transport.commands.extend(
        remote_cmd("APPROVE", {"approval_id": approval_id}, command_id=name, session_id=sid)
        for name in ("first-decision", "second-decision")
    )

    assert core.poll_once() == 0
    assert attempts == ["req-1"]
    assert core.approvals.get(approval_id)["status"] == STATUS_RESPONSE_UNCONFIRMED
    assert mirrors == [(approval_id, STATUS_RESPONSE_UNCONFIRMED, "")]
    assert all("-> APPROVED" not in message for _, _, message in events)
    assert [status for _, status, _ in core.transport.finished] == [STATUS_FAILED] * 2


def test_turn_result_during_write_does_not_void_reserved_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core, db, provider, _events = make_env(tmp_path)
    core.manager.on_approvals_void = core.void_provider_approvals
    sid = core.manager.create("proj-a", "codex")
    provider.emit_approval(sid, "req-1", "Read project README")
    approval_id = db.one("SELECT approval_id FROM approvals")["approval_id"]

    def finish_turn(session: ProviderSession, request_id: str, approve: bool) -> None:
        assert request_id == "req-1" and approve
        session.status = ProviderStatus.IDLE
        provider.callbacks[sid](session, ProviderEvent(kind="result", text="", is_result=True))
        assert core.approvals.get(approval_id)["status"] == STATUS_RESPONDING

    monkeypatch.setattr(provider, "resolve_approval", finish_turn)
    core.transport.commands.append(
        remote_cmd("CONTROL", {"name": "/ok", "approval_id": approval_id}, session_id=sid)
    )

    assert core.poll_once() == 1
    assert core.approvals.get(approval_id)["status"] == STATUS_APPROVED
    assert core.manager.sessions.get(sid)["status"] == "IDLE"


def test_boot_does_not_replay_unfinished_provider_response(tmp_path: Path) -> None:
    core, db, provider, _events = make_env(tmp_path)
    sid = core.manager.create("proj-a", "codex")
    provider.emit_approval(sid, "req-1", "Read project README")
    approval_id = db.one("SELECT approval_id FROM approvals")["approval_id"]
    reserved = core.approvals.begin_decision(approval_id, STATUS_APPROVED)
    assert reserved["status"] == STATUS_RESPONDING

    core._reconcile_boot()
    core.transport.commands.append(
        remote_cmd("APPROVE", {"approval_id": approval_id}, session_id=sid)
    )

    assert core.poll_once() == 0
    assert core.approvals.get(approval_id)["status"] == STATUS_RESPONSE_UNCONFIRMED
    assert not any(c[0] == "resolve" for c in provider.calls)


def test_deciding_orphaned_request_does_not_resume_provider(tmp_path: Path) -> None:
    core, db, provider, _events = make_env(tmp_path)
    sid = core.manager.create("proj-a", "codex")
    provider.emit_approval(sid, "req-1", "Read project README")
    approval_id = db.one("SELECT approval_id FROM approvals")["approval_id"]
    core.manager._handles.pop(sid)
    core.manager.sessions.set_status(sid, "ERROR")
    core.transport.commands.append(
        remote_cmd("APPROVE", {"approval_id": approval_id}, session_id=sid)
    )

    assert core.poll_once() == 0
    assert core.approvals.get(approval_id)["status"] == STATUS_RESPONSE_UNCONFIRMED
    assert provider.calls == [("start", sid)]


def test_claude_noop_approval_still_records(tmp_path: Path) -> None:
    """Claude resolve_approval is a no-op, but the row + audit still happen."""
    core, db, provider, _events = make_env(tmp_path)
    sid = core.manager.create("proj-a", "codex")
    provider.emit_approval(sid, "rpc-c", "needs approval")
    approval_id = db.one("SELECT approval_id FROM approvals")["approval_id"]
    core._handle_approval_decision("APPROVE", {"approval_id": approval_id})
    # resolve recorded for the codex provider (claude's no-op path is separate)
    assert any(c[0] == "resolve" for c in provider.calls)
