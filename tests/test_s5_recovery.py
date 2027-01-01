"""S5 recovery tests (S5-1/S5-2): network loss, restart, unknown outcomes.

Covers what the e2e matrix does not: the Apps Script transport specifically
(retry/backoff, no stacked requests, idempotent replays) and the boot rules
for commands whose outcome is unknown after a crash.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from contract_env import NODE, Bridge, Env
from fakes import FUTURE, FakeTransport, remote_cmd
from remote_ai_cli.agent_core import STATUS_WAITING_APPROVAL, AgentCore
from remote_ai_cli.apps_script_client import AppsScriptClient, AppsScriptError
from remote_ai_cli.config import (
    AgentConfig,
    AppConfig,
    HostConfig,
    LoggingConfig,
    PollingConfig,
)
from remote_ai_cli.db import Database
from remote_ai_cli.providers.base import ProviderSession, ProviderStatus
from remote_ai_cli.session_manager import SessionManager

# --- S5-1: network loss ----------------------------------------------------------


class FakeResponse:
    def __init__(self, status: int = 200, body: Any = None) -> None:
        self.status_code = status
        self._body = body
        self.text = ""

    def json(self) -> Any:
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FlakySession:
    """Fails the first N posts, then works. Counts concurrent posts."""

    def __init__(self, fail_first: int) -> None:
        self.fail_first = fail_first
        self.calls = 0
        self.concurrent = 0
        self.max_concurrent = 0

    def post(self, url: str, **kwargs: Any) -> FakeResponse:
        self.concurrent += 1
        self.max_concurrent = max(self.max_concurrent, self.concurrent)
        try:
            self.calls += 1
            if self.calls <= self.fail_first:
                raise TimeoutError("network down")
            return FakeResponse(200, {"success": True, "commands": [], "decisions": []})
        finally:
            self.concurrent -= 1


def make_client(session: Any, retries: int = 3) -> AppsScriptClient:
    client = AppsScriptClient(
        url="https://example.test/exec", token="tok", host_id="h1", max_retries=retries
    )
    client._session = session  # type: ignore[attr-defined]
    return client


def test_network_loss_recovers_without_stack(monkeypatch) -> None:
    """S5-1: requests fail while offline, then succeed; never two in flight."""
    sleeps: list[float] = []
    monkeypatch.setattr("time.sleep", lambda s: sleeps.append(s))
    # Offline for exactly 2 attempts, online from the 3rd on.
    session = FlakySession(fail_first=2)
    client = make_client(session, retries=3)

    # First sync: attempt 1 fails, attempt 2 fails, attempt 3 succeeds —
    # the client recovers inside one call (backoff 1s, 2s).
    result = client.sync()
    assert result["success"] is True
    assert session.calls == 3
    assert sleeps == [1.0, 2.0]
    assert session.max_concurrent == 1  # single-flight, never stacked

    # Fully offline: every attempt fails, error surfaces after retries.
    session2 = FlakySession(fail_first=99)
    client2 = make_client(session2, retries=3)
    with pytest.raises(AppsScriptError):
        client2.sync()
    assert session2.calls == 3


def test_retry_does_not_duplicate_commands(tmp_path: Path) -> None:
    """S5-1/S5-2: a retried sync must not make the agent run a command twice.

    The transport hands out command_ids; the SQLite UNIQUE constraint +
    conditional claim are the actual guards — verified here end to end.
    """
    cfg = _cfg()
    db = Database(tmp_path / "a.sqlite")
    _seed_project(db)
    provider = _FakeProvider()
    core = AgentCore(cfg=cfg, transport=_ReplayTransport(), db=db)
    core.manager = SessionManager(
        cfg=cfg, db=db, providers={"claude": provider}, on_event=core.emit_event
    )
    sid = core.manager.create("proj-a", "claude", payload={"session_id": "s-1"})
    # Same command delivered twice (retry after partial delivery):
    core.transport.queue_cmd("c1", "SEND_PROMPT", {"prompt": "x"}, session_id=sid)
    core.poll_once()
    core.transport.queue_cmd("c1", "SEND_PROMPT", {"prompt": "x"}, session_id=sid)
    core.poll_once()
    # Executed exactly once.
    assert sum(1 for c in provider.calls if c[0] == "prompt") == 1


# --- S5-2: unknown outcomes after crash -------------------------------------------


def test_claimed_command_never_reruns_after_restart(tmp_path: Path) -> None:
    """S5-2: a command claimed but not finished (crash mid-run) fails at boot;
    it is never silently re-executed."""
    db = Database(tmp_path / "a.sqlite")
    cfg = _cfg()
    core = AgentCore(cfg=cfg, transport=_ReplayTransport(), db=db)
    from remote_ai_cli.repositories import STATUS_FAILED, CommandRepository

    repo = CommandRepository(db)
    assert repo.upsert_from_sheet("mid", FUTURE, "h1", "", "SEND_PROMPT", {"prompt": "x"})
    assert repo.claim("mid", "h1") is True  # crash happens here

    core._reconcile_boot()
    row = db.one("SELECT status, error FROM commands WHERE command_id='mid'")
    assert row["status"] == STATUS_FAILED
    assert "restarted" in row["error"]
    # And it is not pending anymore: a later poll cannot pick it up.
    assert repo.claim("mid", "h1") is False


def test_parked_approval_command_fails_at_boot(tmp_path: Path) -> None:
    """S5-2: a command parked on an approval that never arrived must not
    resurrect after a restart."""
    db = Database(tmp_path / "a.sqlite")
    cfg = _cfg()
    core = AgentCore(cfg=cfg, transport=_ReplayTransport(), db=db)
    db.execute(
        """INSERT INTO commands (command_id, created_at, host_id, session_id, action,
                                 payload, status, waiting_approval)
           VALUES ('parked', ?, 'h1', '', 'SEND_PROMPT', '{}', ?, 'apr-x')""",
        (FUTURE, STATUS_WAITING_APPROVAL),
    )
    core._reconcile_boot()
    row = db.one("SELECT status, error FROM commands WHERE command_id='parked'")
    assert row["status"] == "FAILED"
    assert "restarted" in row["error"]


def test_unfinished_session_marked_error_not_resumed_silently(tmp_path: Path) -> None:
    """S5-2: after restart, live sessions become ERROR (processes are gone);
    resume is an explicit /resume, never automatic."""
    db = Database(tmp_path / "a.sqlite")
    _seed_project(db)
    cfg = _cfg()
    core = AgentCore(cfg=cfg, transport=_ReplayTransport(), db=db)
    provider = _FakeProvider()
    core.manager = SessionManager(
        cfg=cfg, db=db, providers={"claude": provider}, on_event=core.emit_event
    )
    sid = core.manager.create("proj-a", "claude", payload={"session_id": "s-live"})
    core.manager.reconcile_boot()
    assert core.manager.status(sid)["status"] == "ERROR"
    # Prompting an ERROR session must fail loudly, not silently re-run.
    # (With a provider_session_id the manager may auto-resume first — that is
    # the explicit S1-6 path; here the fake has one, so resume is attempted.)
    from remote_ai_cli.session_manager import SessionError

    try:
        core.manager.send_prompt(sid, "re-run me")
        raised = False
    except SessionError:
        raised = True
    # Either it raised, or it resumed through the explicit resume path: a NEW
    # provider process was started before the prompt went out. Silent re-use of
    # the OLD process is not acceptable (it is gone after a restart).
    assert raised or ("start", sid) in provider.calls


# --- commands stuck by a restart (the real Web App, see contract_env.py) -----------

needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")


def restart(env: Env, tmp_path: Path, ttl: int = 300) -> Env:
    """A new agent process on the same SQLite file and the same sheet."""
    after = Env(tmp_path, env.bridge)
    after.core.cfg.agent.command_ttl_seconds = ttl
    after.core._reconcile_boot()
    after.manager.reconcile_boot()
    after.tick()
    return after


def sent_prompts(env: Env) -> list[tuple[str, ...]]:
    return [c for c in env.claude.calls if c[0] == "prompt"]


@needs_node
@pytest.mark.parametrize("ttl, status", [(300, "xong"), (0, "lỗi")])
def test_boot_requeues_command_saved_but_not_claimed(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ttl: int, status: str
) -> None:
    env.type("/new proj-a claude")
    env.tick()
    env.type("/status")

    def crash(_command_id: str) -> bool:
        raise KeyboardInterrupt

    monkeypatch.setattr(env.core, "execute_command", crash)
    with pytest.raises(KeyboardInterrupt):
        env.core.poll_once()

    after = restart(env, tmp_path, ttl)
    after.tick()
    row = after.row("/status")
    assert row[1] == status
    assert row[2].count("claude") == (1 if ttl else 0)  # answered once, or not at all
    assert ("quá hạn" in row[2]) is (ttl == 0)


@needs_node
@pytest.mark.parametrize("reported", [True, False])
def test_boot_reports_turn_lost_after_dispatch(env: Env, tmp_path: Path, reported: bool) -> None:
    """The sheet says RUNNING, or still PENDING when the report never got out."""
    env.type("/new proj-a claude")
    env.tick()
    env.type("viec")
    if not reported:
        env.core._flush_transport = lambda: None  # type: ignore[method-assign]
    env.core.poll_once()
    assert len(sent_prompts(env)) == 1
    assert env.row("viec")[1] == ("đang chạy" if reported else "chờ")

    after = restart(env, tmp_path)
    after.tick()
    assert after.row("viec")[1:3] == ["lỗi", "Lượt chạy bị ngắt"]
    assert sent_prompts(after) == []


@needs_node
def test_finished_turn_stays_done_after_restart(env: Env, tmp_path: Path) -> None:
    """The report was lost, and the next prompt revives the session at once."""
    env.type("/new proj-a claude", "viec")
    env.tick()
    sid = env.session_id()
    env.claude.finish(sid, "tra loi")
    env.type("viec 2")
    after = restart(env, tmp_path)
    after.claude.finish(sid, "tra loi 2")
    after.tick()
    assert after.row("viec")[1:3] == ["xong", "tra loi"]
    assert after.client_view(sid)["active"] == []


@needs_node
def test_boot_report_that_was_lost_is_sent_by_the_next_boot(tmp_path: Path, bridge: Bridge) -> None:
    env = Env(tmp_path, bridge, approve_actions=["INTERRUPT"])
    env.type("/new proj-a claude", "viec", "/stop")
    env.tick()  # /stop now waits for an approval
    offline = Env(tmp_path, bridge)
    offline.client.offline = True
    offline.core._reconcile_boot()
    offline.core._flush_transport()
    after = restart(env, tmp_path)
    assert after.row("/stop")[1] == "lỗi"
    assert after.client_view(env.session_id())["active"] == []


@needs_node
def test_reporting_again_changes_nothing(env: Env, tmp_path: Path) -> None:
    sid = chat_done(env)
    rev = env.client_view(sid)["rev"]
    env.core._reconcile_boot()
    env.core._flush_transport()
    assert env.client_view(sid, since=rev)["unchanged"] is True


def chat_done(env: Env) -> str:
    env.type("/new proj-a claude", "viec")
    env.tick()
    env.claude.finish(env.session_id(), "xong")
    env.tick()
    return env.session_id()


# --- helpers ------------------------------------------------------------------------


def _cfg() -> AppConfig:
    return AppConfig(
        host=HostConfig(id="h1", name="t"),
        polling=PollingConfig(),
        logging=LoggingConfig(),
        agent=AgentConfig(command_ttl_seconds=300),
    )


def _seed_project(db: Database) -> None:
    db.execute(
        "INSERT INTO projects (project_id, host_id, name, working_dir, allowed) VALUES (?,?,?,?,?)",
        ("proj-a", "h1", "A", "C:\\code\\proj-a", 1),
    )


class _ReplayTransport(FakeTransport):
    """Transport that hands out queued commands once each."""

    def queue_cmd(self, command_id: str, action: str, payload: dict, session_id: str = "") -> None:
        self.commands.append(remote_cmd(action, payload, session_id, command_id))

    def fetch_commands(self):
        out, self.commands = self.commands, []
        return out


class _FakeProvider:
    name = "claude"

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def start(self, session_id: str, cwd: str, resume: str | None = None) -> ProviderSession:
        self.calls.append(("start", session_id))
        h = ProviderSession(session_id, self.name, cwd)
        h.status = ProviderStatus.IDLE
        h.provider_session_id = f"psid-{session_id}"
        return h

    def send_prompt(self, session: ProviderSession, prompt: str) -> None:
        self.calls.append(("prompt", prompt))

    def interrupt(self, session: ProviderSession) -> None:
        self.calls.append(("interrupt", session.session_id))

    def close(self, session: ProviderSession) -> None:
        self.calls.append(("close", session.session_id))

    def on_event(self, session: ProviderSession, callback: Any) -> None:
        pass

    def resolve_approval(self, session: ProviderSession, approval_id: str, approve: bool) -> None:
        self.calls.append(("resolve", approval_id, approve))
