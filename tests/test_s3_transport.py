"""S3 tests: AppsScriptClient transport + typed command decoding + control dispatch."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from fakes import FakeTransport
from remote_ai_cli.agent_core import AgentCore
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
from remote_ai_cli.transport_apps_script import AppsScriptTransport, classify_typed

# --- classify_typed (S3-4) -------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("sửa file config", ("SEND_PROMPT", {"prompt": "sửa file config"})),
        (
            "/new proj-a claude api",
            (
                "CONTROL",
                {
                    "name": "/new",
                    "project_id": "proj-a",
                    "provider": "claude",
                    "title": "api",
                    "args": ["proj-a", "claude", "api"],
                },
            ),
        ),
        ("/stop", ("CONTROL", {"name": "/stop", "args": [], "session_id": ""})),
        ("/mode plan", ("CONTROL", {"name": "/mode", "mode": "plan", "args": ["plan"]})),
        ("/no vì sao", ("CONTROL", {"name": "/no", "reason": "vì sao", "args": ["vì", "sao"]})),
        ("/launch missiles", ("UNKNOWN_COMMAND", {"text": "/launch missiles"})),
        ("", ("", {})),
    ],
)
def test_classify_typed(text: str, expected: tuple) -> None:
    action, payload = classify_typed(text)
    assert action == expected[0]
    for key, value in expected[1].items():
        if key == "session_id":
            continue  # filled by the transport, not the parser
        assert payload.get(key) == value, f"{key}: {payload.get(key)!r} != {value!r}"


# --- AppsScriptTransport decoding ------------------------------------------------


class FakeClient:
    """Records sync payloads; returns scripted responses."""

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self.responses = list(responses)
        self.syncs: list[dict[str, Any]] = []

    def sync(self, **kwargs: Any) -> dict[str, Any]:
        self.syncs.append(kwargs)
        if self.responses:
            return self.responses.pop(0)
        return {"success": True, "commands": [], "decisions": [], "projects": []}

    def claim(self, command_id: str) -> dict[str, Any] | None:
        return None

    def health_check(self) -> bool:
        return True


def test_transport_decodes_typed_prompt() -> None:
    client = FakeClient(
        [
            {
                "success": True,
                "commands": [
                    {
                        "command_id": "cmd-1",
                        "row_id": "cmd-1",
                        "session_id": "s1",
                        "content": "hello",
                        "note": "prompt",
                        "created_at": "2026-01-01T00:00:00Z",
                    }
                ],
                "server_time": "2026-01-01T00:01:30.000Z",
            }
        ]
    )
    transport = AppsScriptTransport(client, host_id="h1")  # type: ignore[arg-type]
    cmds = transport.fetch_commands()
    assert len(cmds) == 1
    assert cmds[0].age_seconds == 90
    assert cmds[0].action == "SEND_PROMPT"
    assert cmds[0].payload == {"prompt": "hello"}
    assert cmds[0].ref == "cmd-1"


def test_transport_decodes_control_and_unknown() -> None:
    client = FakeClient(
        [
            {
                "success": True,
                "commands": [
                    {"command_id": "c1", "row_id": "c1", "content": "/stop", "note": "/stop"},
                    {"command_id": "c2", "row_id": "c2", "content": "/bogus x", "note": "unknown"},
                ],
                "decisions": [],
            }
        ]
    )
    transport = AppsScriptTransport(client, host_id="h1")  # type: ignore[arg-type]
    cmds = transport.fetch_commands()
    assert cmds[0].action == "CONTROL"
    assert cmds[0].age_seconds == 0.0  # no timestamps: never treated as expired
    assert cmds[1].action == "UNKNOWN_COMMAND"


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("/approval-confirm approve apr-1", {"name": "/ok", "approval_id": "apr-1"}),
        (
            "/approval-confirm deny apr-1 chưa xác nhận",
            {"name": "/no", "approval_id": "apr-1", "reason": "chưa xác nhận"},
        ),
    ],
)
def test_transport_decodes_bound_approval(content: str, expected: dict[str, str]) -> None:
    row = {"content": content, "approval_id": "apr-1"}
    assert AppsScriptTransport._decode(row) == ("CONTROL", expected)
    # The parser used by older agents never recognizes the new wire command.
    assert classify_typed(content) == ("UNKNOWN_COMMAND", {"text": content})


@pytest.mark.parametrize(
    ("content", "approval_id"),
    [
        ("/ok", ""),
        ("/ok apr-1", "apr-1"),
        ("/no lý do", "apr-1"),
        ("/approval-confirm approve apr-1", "apr-2"),
        ("/approval-confirm deny apr-1", ""),
        ("/approval-confirm approve apr-1 extra", "apr-1"),
    ],
)
def test_transport_rejects_unbound_approval(content: str, approval_id: str) -> None:
    row = {"content": content, "approval_id": approval_id}
    assert AppsScriptTransport._decode(row) == ("UNKNOWN_COMMAND", {"text": content})


def test_transport_mirrors_batched() -> None:
    client = FakeClient([])
    transport = AppsScriptTransport(client, host_id="h1")  # type: ignore[arg-type]
    transport.mark_claimed("cmd-9")
    transport.mark_finished("cmd-9", "DONE")
    transport.mirror_session("s1", {"session_id": "s1", "status": "IDLE"})
    transport.mirror_approval_decided("apr-1", "APPROVED", "user")
    transport.flush_pending()
    assert len(client.syncs) == 1
    sent = client.syncs[0]
    assert sent["command_updates"] == [
        {"command_id": "cmd-9", "status": "CLAIMED"},
        {"command_id": "cmd-9", "status": "DONE", "error": ""},
    ]
    assert sent["sessions"] == [{"session_id": "s1", "status": "IDLE"}]
    assert sent["approvals"][0]["approval_id"] == "apr-1"


def test_transport_output_capped() -> None:
    client = FakeClient([])
    transport = AppsScriptTransport(client, host_id="h1", max_output_rows_per_sync=3)  # type: ignore[arg-type]
    rows = [[f"ev-{i}", i, "h1", "s1", "stdout", f"c{i}", "ts", "TRUE"] for i in range(10)]
    transport.append_output(rows)
    assert len(client.syncs[0]["events"]) == 3


# --- AppsScriptClient (S3-1) -------------------------------------------------------


class FakeResponse:
    def __init__(self, status: int = 200, body: Any = None, text: str = "") -> None:
        self.status_code = status
        self._body = body
        self.text = text

    def json(self) -> Any:
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeSession:
    def __init__(self, responses: list[FakeResponse]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"url": url, **kwargs})
        if self.responses:
            return self.responses.pop(0)
        return FakeResponse(500, text="server error")


def make_client(session: FakeSession, retries: int = 2) -> AppsScriptClient:
    client = AppsScriptClient(
        url="https://example.test/exec", token="tok", host_id="h1", max_retries=retries
    )
    client._session = session  # type: ignore[attr-defined]
    return client


def test_client_success_no_retry() -> None:
    session = FakeSession([FakeResponse(200, {"success": True, "commands": []})])
    client = make_client(session)
    result = client.sync(heartbeat=True)
    assert result["success"] is True
    assert len(session.calls) == 1
    body = json.loads(session.calls[0]["data"])
    assert body["token"] == "tok"
    assert body["action"] == "sync"
    assert body["heartbeat"] is True


def test_client_retries_on_5xx_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.sleep", lambda s: None)
    session = FakeSession(
        [FakeResponse(503, text="busy"), FakeResponse(200, {"success": True, "commands": []})]
    )
    client = make_client(session, retries=3)
    assert client.sync()["success"] is True
    assert len(session.calls) == 2


def test_client_no_retry_on_4xx(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.sleep", lambda s: None)
    session = FakeSession([FakeResponse(403, text="forbidden")])
    client = make_client(session, retries=3)
    with pytest.raises(AppsScriptError, match="403"):
        client.sync()
    assert len(session.calls) == 1  # 4xx is final


def test_client_app_error_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.sleep", lambda s: None)
    session = FakeSession([FakeResponse(200, {"success": False, "error": "busy, retry"})])
    client = make_client(session, retries=3)
    with pytest.raises(AppsScriptError, match="busy"):
        client.sync()
    assert len(session.calls) == 1


def test_client_payload_too_large() -> None:
    session = FakeSession([])
    client = make_client(session)
    huge = [{"event_id": "x", "session_id": "s", "stream": "stdout", "chunk": "y" * 1_000_000}]
    with pytest.raises(AppsScriptError, match="too large"):
        client.sync(events=huge)
    assert session.calls == []


def test_client_rejects_missing_config() -> None:
    with pytest.raises(ValueError, match="url"):
        AppsScriptClient(url="", token="t", host_id="h")
    with pytest.raises(ValueError, match="token"):
        AppsScriptClient(url="u", token="", host_id="h")


# --- control dispatch through AgentCore (S3-5) --------------------------------------


class FakeProvider:
    name = "claude"

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def start(self, session_id: str, cwd: str, resume: str | None = None) -> ProviderSession:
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

    def on_event(self, session: ProviderSession, callback: Any) -> None:
        pass

    def resolve_approval(self, session: ProviderSession, approval_id: str, approve: bool) -> None:
        self.calls.append(("approve", approval_id, approve))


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
        ("proj-a", "h1", "A", str(tmp_path), 1),
    )
    core = AgentCore(cfg=cfg, transport=FakeTransport(), db=db)
    events: list[tuple[str, str, str]] = []
    core._sink = lambda sid, stream, text: events.append((sid, stream, text))
    provider = FakeProvider()
    core.manager = SessionManager(
        cfg=cfg, db=db, providers={"claude": provider}, on_event=core.emit_event
    )
    return core, db, provider, events


_counter = 0


def run_typed(
    core: AgentCore,
    db: Database,
    text: str,
    command_id: str | None = None,
    session_id: str = "",
) -> None:
    global _counter
    _counter += 1
    cid = command_id or f"c-t{_counter}"
    action, payload = classify_typed(text)
    assert core.cmd_repo.upsert_from_sheet(
        cid, "2999-01-01T00:00:00+00:00", "h1", session_id, action, payload
    )
    core.execute_command(cid)


def test_control_help_and_projects(tmp_path: Path) -> None:
    core, db, _p, events = make_env(tmp_path)
    run_typed(core, db, "/help")
    assert any("/new" in t for (_, _, t) in events)
    run_typed(core, db, "/projects")
    assert any("proj-a" in t for (_, _, t) in events)


def test_control_new_creates_session(tmp_path: Path) -> None:
    core, db, provider, _e = make_env(tmp_path)
    run_typed(core, db, "/new proj-a claude my session")
    rows = db.query("SELECT * FROM sessions")
    assert len(rows) == 1
    assert rows[0]["provider"] == "claude"
    assert provider.calls and provider.calls[0][0] == "start"


def test_control_stop_end_resume(tmp_path: Path) -> None:
    core, db, provider, _e = make_env(tmp_path)
    run_typed(core, db, "/new proj-a claude")
    sid = db.one("SELECT session_id FROM sessions")["session_id"]
    run_typed(core, db, "/stop", command_id="c2", session_id=sid)
    assert ("interrupt", sid) in provider.calls
    run_typed(core, db, "/end", command_id="c3", session_id=sid)
    assert ("close", sid) in provider.calls
    assert db.one("SELECT status FROM sessions WHERE session_id=?", (sid,))["status"] == "CLOSED"


def test_control_unknown_command_fails_clearly(tmp_path: Path) -> None:
    core, db, _p, _e = make_env(tmp_path)
    run_typed(core, db, "/launch missiles", command_id="c4")
    row = db.one("SELECT status, error FROM commands WHERE command_id='c4'")
    assert row["status"] == "FAILED"
    assert "không hợp lệ" in row["error"]


def test_control_targets_session_of_command(tmp_path: Path) -> None:
    """The sheet says which session is open; recency must not matter."""
    core, db, provider, _events = make_env(tmp_path)
    run_typed(core, db, "/new proj-a claude one")
    s1 = db.one("SELECT session_id FROM sessions ORDER BY rowid LIMIT 1")["session_id"]
    run_typed(core, db, "/new proj-a claude two", command_id="c2")
    run_typed(core, db, "/stop", command_id="c4", session_id=s1)
    assert [c for c in provider.calls if c[0] == "interrupt"] == [("interrupt", s1)]
