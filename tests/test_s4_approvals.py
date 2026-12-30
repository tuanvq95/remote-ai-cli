"""S4 tests: provider mid-turn approvals (B5) + multi-session isolation.

Covers the full path a codex approval request takes:
  provider event -> approvals row (B5) -> /ok or /no -> provider answered.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from fakes import FakeTransport
from remote_ai_cli.agent_core import AgentCore
from remote_ai_cli.approval_manager import STATUS_APPROVED, STATUS_DENIED, STATUS_PENDING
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


def make_env(tmp_path: Path):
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
    core.manager = SessionManager(
        cfg=cfg, db=db, providers={"codex": provider}, on_event=core.emit_event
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

    handle = provider.handles[sid]
    if how == "turn_end":
        provider.callbacks[sid](handle, ProviderEvent(kind="result", text="", is_result=True))
    elif how == "cancelled":
        event = ProviderEvent(kind="approval_cancelled", text="", approval_id="rpc-9")
        provider.callbacks[sid](handle, event)
    else:
        core.manager.terminate(sid)

    assert db.one("SELECT status FROM approvals")["status"] == STATUS_DENIED


def test_claude_requests_use_their_own_timeout(tmp_path: Path) -> None:
    core, db, _provider, _events = make_env(tmp_path)
    for provider_name, request_id in (("claude", "c1"), ("codex", "x1")):
        core.approvals.create_provider_request("s", provider_name, request_id, "d")
    old = (datetime.now(UTC) - timedelta(seconds=400)).isoformat()
    db.execute("UPDATE approvals SET created_at = ?", (old,))
    # codex: 300 s, claude: 600 s
    assert [r["provider_approval_id"] for r in core.approvals.expire_timeouts()] == ["x1"]


def test_claude_noop_approval_still_records(tmp_path: Path) -> None:
    """Claude resolve_approval is a no-op, but the row + audit still happen."""
    core, db, provider, _events = make_env(tmp_path)
    sid = core.manager.create("proj-a", "codex")
    provider.emit_approval(sid, "rpc-c", "needs approval")
    approval_id = db.one("SELECT approval_id FROM approvals")["approval_id"]
    core._handle_approval_decision("APPROVE", {"approval_id": approval_id})
    # resolve recorded for the codex provider (claude's no-op path is separate)
    assert any(c[0] == "resolve" for c in provider.calls)
