"""Tests for M08 SessionManager + M06 dispatch through AgentCore."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from remote_ai_cli.config import (
    AgentConfig,
    AppConfig,
    ClaudeConfig,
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
    ST_CLOSED,
    ST_ERROR,
    ST_IDLE,
    SessionError,
    SessionManager,
)

WORKDIR = "C:\\code\\proj-a"


def make_cfg(root_dirs: list[str] | None = None) -> AppConfig:
    return AppConfig(
        host=HostConfig(id="h1", name="test"),
        polling=PollingConfig(),
        logging=LoggingConfig(),
        agent=AgentConfig(
            command_ttl_seconds=300,
            project_root_dirs=root_dirs or [],
            claude=ClaudeConfig(),
        ),
    )


class FakeProvider:
    """In-memory SessionProvider: records calls, emits scripted events."""

    name = "claude"

    def __init__(self) -> None:
        self.started: list[tuple[str, str]] = []
        self.prompts: list[tuple[str, str]] = []
        self.interrupted: list[str] = []
        self.closed: list[str] = []
        self.callbacks: dict[str, Any] = {}
        self.fail_start = False

    def start(self, session_id: str, cwd: str) -> ProviderSession:
        if self.fail_start:
            raise RuntimeError("claude CLI not found")
        self.started.append((session_id, cwd))
        handle = ProviderSession(session_id=session_id, provider=self.name, cwd=cwd)
        handle.status = ProviderStatus.IDLE
        return handle

    def send_prompt(self, session: ProviderSession, prompt: str) -> None:
        self.prompts.append((session.session_id, prompt))

    def interrupt(self, session: ProviderSession) -> None:
        self.interrupted.append(session.session_id)

    def close(self, session: ProviderSession) -> None:
        self.closed.append(session.session_id)

    def resolve_approval(self, session: ProviderSession, approval_id: str, approve: bool) -> None:
        self.calls.append(("approve", approval_id, approve))

    def on_event(self, session: ProviderSession, callback: Any) -> None:
        self.callbacks[session.session_id] = callback

    # test helper
    def emit(self, session_id: str, event: ProviderEvent) -> None:
        handle = next(h for h in [ProviderSession(session_id, self.name, WORKDIR)])
        self.callbacks[session_id](handle, event)


@pytest.fixture
def db(tmp_path: Path) -> Database:
    return Database(tmp_path / "agent.sqlite")


@pytest.fixture
def allowed_project(db: Database) -> None:
    db.execute(
        "INSERT INTO projects (project_id, host_id, name, working_dir, allowed) VALUES (?,?,?,?,?)",
        ("proj-a", "h1", "A", WORKDIR, 1),
    )


@pytest.fixture
def events() -> list[tuple[str, str, str]]:
    return []


def make_manager(
    db: Database,
    events: list[tuple[str, str, str]],
    provider: FakeProvider | None = None,
    max_sessions: int = 10,
    root_dirs: list[str] | None = None,
) -> tuple[SessionManager, FakeProvider]:
    provider = provider or FakeProvider()
    mgr = SessionManager(
        cfg=make_cfg(root_dirs),
        db=db,
        providers={"claude": provider},
        on_event=lambda sid, stream, text: events.append((sid, stream, text)),
        max_sessions=max_sessions,
    )
    return mgr, provider


# --- create -------------------------------------------------------------------


def test_create_success(db, allowed_project, events) -> None:
    mgr, prov = make_manager(db, events)
    sid = mgr.create("proj-a", "claude", title="my session")
    assert prov.started == [(sid, WORKDIR)]
    row = mgr.status(sid)
    assert row["status"] == "IDLE"
    assert row["provider"] == "claude"
    assert any("created" in t for (_, _, t) in events)


def test_create_unknown_project_rejected(db, allowed_project, events) -> None:
    mgr, prov = make_manager(db, events)
    with pytest.raises(SessionError, match="Unknown project"):
        mgr.create("proj-ghost", "claude")
    assert prov.started == []


def test_create_non_whitelisted_project_rejected(db, events) -> None:
    # project exists but allowed=0 -> E2E-15
    db.execute(
        "INSERT INTO projects (project_id, host_id, name, working_dir, allowed) VALUES (?,?,?,?,?)",
        ("proj-bad", "h1", "B", WORKDIR, 0),
    )
    mgr, prov = make_manager(db, events)
    with pytest.raises(SessionError, match="whitelist"):
        mgr.create("proj-bad", "claude")
    assert prov.started == []


def test_create_unknown_provider_rejected(db, allowed_project, events) -> None:
    mgr, _prov = make_manager(db, events)
    with pytest.raises(SessionError, match=r"gpt5.*Đang có: claude"):
        mgr.create("proj-a", "gpt5")


def test_payload_cwd_cannot_override_project_dir(db, allowed_project, events) -> None:
    """S1-3/B6: the working dir comes from the project row only — a payload
    cwd is ignored, so a malicious payload cannot point the session elsewhere."""
    mgr, prov = make_manager(db, events)
    sid = mgr.create("proj-a", "claude", payload={"cwd": "C:\\evil\\elsewhere"})
    assert prov.started == [(sid, WORKDIR)]  # payload cwd ignored, project dir used


def test_working_dir_outside_roots_rejected(db, allowed_project, events) -> None:
    mgr, prov = make_manager(db, events, root_dirs=["D:\\allowed"])
    with pytest.raises(SessionError, match="outside allowed roots"):
        mgr.create("proj-a", "claude")  # project dir C:\code\proj-a is outside D:\allowed
    assert prov.started == []


def test_root_prefix_sibling_is_rejected(db, allowed_project, events) -> None:
    """B6: root C:\\work must NOT accept C:\\work-secret (directory-aware)."""
    db.execute(
        "UPDATE projects SET working_dir = ? WHERE project_id = 'proj-a'",
        ("C:\\work-secret",),
    )
    mgr, prov = make_manager(db, events, root_dirs=["C:\\work"])
    with pytest.raises(SessionError, match="outside allowed roots"):
        mgr.create("proj-a", "claude")
    assert prov.started == []


def test_max_session_limit(db, allowed_project, events) -> None:
    mgr, _ = make_manager(db, events, max_sessions=2)
    mgr.create("proj-a", "claude")
    mgr.create("proj-a", "claude")
    with pytest.raises(SessionError, match="Session limit"):
        mgr.create("proj-a", "claude")


# --- prompts / interrupt / terminate -------------------------------------------


def test_send_prompt_routes_to_correct_session(db, allowed_project, events) -> None:
    """E2E-10: two sessions, prompts never cross."""
    mgr, prov = make_manager(db, events)
    s1 = mgr.create("proj-a", "claude")
    s2 = mgr.create("proj-a", "claude")
    mgr.send_prompt(s1, "first")
    mgr.send_prompt(s2, "second")
    assert prov.prompts == [(s1, "first"), (s2, "second")]


def test_send_prompt_empty_rejected(db, allowed_project, events) -> None:
    mgr, prov = make_manager(db, events)
    sid = mgr.create("proj-a", "claude")
    with pytest.raises(SessionError, match="Empty prompt"):
        mgr.send_prompt(sid, "   ")
    assert prov.prompts == []


def test_prompt_to_unknown_session_rejected(db, allowed_project, events) -> None:
    mgr, _ = make_manager(db, events)
    with pytest.raises(SessionError, match="Unknown session"):
        mgr.send_prompt("nope", "hello")


def test_terminate_one_leaves_other_alive(db, allowed_project, events) -> None:
    mgr, prov = make_manager(db, events)
    s1 = mgr.create("proj-a", "claude")
    s2 = mgr.create("proj-a", "claude")
    mgr.terminate(s1)
    assert prov.closed == [s1]
    assert mgr.status(s1)["status"] == ST_CLOSED
    assert mgr.status(s2)["status"] == "IDLE"  # unaffected (M08 acceptance)
    mgr.send_prompt(s2, "still works")
    assert prov.prompts == [(s2, "still works")]


def test_terminate_idempotent(db, allowed_project, events) -> None:
    mgr, prov = make_manager(db, events)
    sid = mgr.create("proj-a", "claude")
    mgr.terminate(sid)
    mgr.terminate(sid)  # second call: no error, no double close
    assert prov.closed == [sid]


# --- provider session id persistence (M06) ----------------------------------------


def test_provider_session_id_persisted_from_event(db, allowed_project, events) -> None:
    mgr, prov = make_manager(db, events)
    sid = mgr.create("proj-a", "claude")
    prov.emit(
        sid,
        ProviderEvent(kind="system", text="init", provider_session_id="psid-123"),
    )
    row = db.one("SELECT provider_session_id FROM sessions WHERE session_id = ?", (sid,))
    assert row["provider_session_id"] == "psid-123"


def test_result_event_updates_status(db, allowed_project, events) -> None:
    mgr, prov = make_manager(db, events)
    sid = mgr.create("proj-a", "claude")
    handle = ProviderSession(sid, "claude", WORKDIR)
    handle.status = ProviderStatus.IDLE
    prov.callbacks[sid](handle, ProviderEvent(kind="result", text="done", is_result=True))
    assert mgr.status(sid)["status"] == ST_IDLE


def test_error_result_marks_error_status(db, allowed_project, events) -> None:
    mgr, prov = make_manager(db, events)
    sid = mgr.create("proj-a", "claude")
    handle = ProviderSession(sid, "claude", WORKDIR)
    handle.status = ProviderStatus.ERROR
    prov.callbacks[sid](
        handle, ProviderEvent(kind="result", text="boom", is_result=True, is_error=True)
    )
    assert mgr.status(sid)["status"] == ST_ERROR


# --- boot reconciliation ------------------------------------------------------------


def test_reconcile_boot_marks_sessions_error(db, allowed_project, events) -> None:
    mgr, _ = make_manager(db, events)
    sid = mgr.create("proj-a", "claude")
    # Simulate agent restart: handles are in-memory only and lost.
    mgr._handles.clear()  # type: ignore[attr-defined]
    mgr.reconcile_boot()
    assert mgr.status(sid)["status"] == ST_ERROR
    # provider process from before restart is gone: prompts must not silently run
    with pytest.raises(SessionError, match="no live process"):
        mgr.send_prompt(sid, "re-run me")


def test_provider_start_error_leaves_no_session(db, allowed_project, events) -> None:
    """A CLI that dies at startup is a failed /new with its reason, not a session."""
    mgr, prov = make_manager(db, events)

    def start(session_id: str, cwd: str) -> ProviderSession:
        return ProviderSession(
            session_id, "claude", cwd, status=ProviderStatus.ERROR, last_error="not logged in"
        )

    prov.start = start  # type: ignore[method-assign]
    with pytest.raises(SessionError, match="not logged in"):
        mgr.create("proj-a", "claude")
    assert db.query("SELECT * FROM sessions") == []


def test_failed_send_does_not_leave_session_running(db, allowed_project, events) -> None:
    mgr, prov = make_manager(db, events)
    sid = mgr.create("proj-a", "claude")

    def send(session: ProviderSession, prompt: str) -> None:
        raise RuntimeError("dead")

    prov.send_prompt = send  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        mgr.send_prompt(sid, "x", ref="c1")
    assert mgr.status(sid)["status"] == ST_IDLE
    assert not mgr.is_pending("c1")


def test_session_stays_running_while_prompts_are_queued(db, allowed_project, events) -> None:
    mgr, prov = make_manager(db, events)
    sid = mgr.create("proj-a", "claude")
    mgr.send_prompt(sid, "a", ref="c1")
    mgr.send_prompt(sid, "b", ref="c2")
    handle = ProviderSession(sid, "claude", WORKDIR, status=ProviderStatus.ERROR)
    failed = ProviderEvent(kind="result", text="boom", is_result=True, is_error=True)
    prov.callbacks[sid](handle, failed)
    assert mgr.status(sid)["status"] == "RUNNING"
    prov.callbacks[sid](handle, failed)
    assert mgr.status(sid)["status"] == ST_ERROR
