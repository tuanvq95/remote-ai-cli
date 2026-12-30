"""Contract tests: the real Apps Script sources <-> the real agent.

Only the Google services (in tests/appsscript_bridge.mjs) and the AI CLI are
faked. Skipped when Node is not installed.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from remote_ai_cli.agent_core import AgentCore
from remote_ai_cli.apps_script_client import AppsScriptClient, AppsScriptError
from remote_ai_cli.config import AgentConfig, AppConfig
from remote_ai_cli.db import Database
from remote_ai_cli.projects import ProjectRegistry
from remote_ai_cli.providers.base import ProviderEvent, ProviderSession, ProviderStatus
from remote_ai_cli.session_manager import SessionManager, attach_approval_recorder
from remote_ai_cli.transport_apps_script import AppsScriptTransport

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

CONTENT, STATUS, REPLY, NOTE = 0, 1, 2, 3


class Bridge:
    def __init__(self) -> None:
        assert NODE is not None
        self.proc = subprocess.Popen(
            [NODE, str(Path(__file__).with_name("appsscript_bridge.mjs"))],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            encoding="utf-8",
        )

    def call(self, op: str, **args: Any) -> Any:
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write(json.dumps({"op": op, **args}) + "\n")
        self.proc.stdin.flush()
        reply = json.loads(self.proc.stdout.readline())
        assert "error" not in reply, reply["error"]
        return reply["ok"]

    def close(self) -> None:
        self.proc.terminate()
        self.proc.wait(timeout=10)


class BridgeClient(AppsScriptClient):
    def __init__(self, bridge: Bridge) -> None:
        super().__init__(url="bridge", token="unused", host_id="h1")
        self.bridge = bridge
        self.offline = False

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        if self.offline:
            raise AppsScriptError("offline")
        data: dict[str, Any] = self.bridge.call("post", body=body)
        assert data["success"], data
        return data


class FakeProvider:
    def __init__(self, name: str) -> None:
        self.name = name
        self.calls: list[tuple[str, ...]] = []
        self.handles: dict[str, ProviderSession] = {}
        self.callbacks: dict[str, Any] = {}

    def start(
        self, session_id: str, cwd: str, resume: str | None = None, mode: str = ""
    ) -> ProviderSession:
        self.calls.append(("start", session_id, mode))
        handle = ProviderSession(session_id=session_id, provider=self.name, cwd=cwd)
        handle.status = ProviderStatus.IDLE
        handle.provider_session_id = resume or f"p-{session_id}"
        self.handles[session_id] = handle
        return handle

    def on_event(self, session: ProviderSession, callback: Any) -> None:
        self.callbacks[session.session_id] = callback

    def send_prompt(self, session: ProviderSession, prompt: str) -> None:
        self.calls.append(("prompt", session.session_id, prompt))
        session.status = ProviderStatus.RUNNING

    def interrupt(self, session: ProviderSession) -> None:
        self.calls.append(("interrupt", session.session_id))

    def close(self, session: ProviderSession) -> None:
        self.calls.append(("close", session.session_id))
        session.status = ProviderStatus.CLOSED

    def resolve_approval(self, session: ProviderSession, approval_id: str, approve: bool) -> None:
        self.calls.append(("approval", approval_id, str(approve)))
        session.status = ProviderStatus.RUNNING

    # --- test drivers ---------------------------------------------------------

    def emit(self, session_id: str, event: ProviderEvent) -> None:
        self.callbacks[session_id](self.handles[session_id], event)

    def finish(self, session_id: str, text: str) -> None:
        self.emit(session_id, ProviderEvent(kind="text", text=text))
        self.handles[session_id].status = ProviderStatus.IDLE
        self.emit(session_id, ProviderEvent(kind="result", text=text, is_result=True))


class Env:
    def __init__(self, tmp_path: Path, bridge: Bridge, **agent: Any) -> None:
        cfg = AppConfig.model_validate(
            {
                "host": {"id": "h1"},
                "polling": {},
                "logging": {},
                "agent": AgentConfig(
                    projects=[{"project_id": "proj-a", "working_dir": str(tmp_path)}], **agent
                ),
            }
        )
        self.bridge = bridge
        self.db = Database(tmp_path / "agent.sqlite")
        ProjectRegistry(cfg, self.db).sync()
        self.client = BridgeClient(bridge)
        self.transport = AppsScriptTransport(self.client, "h1")
        self.core = AgentCore(cfg, self.transport, self.db)
        self.claude = FakeProvider("claude")
        self.manager = SessionManager(
            cfg, self.db, {"claude": self.claude}, on_event=self.core.emit_event
        )
        self.core.manager = self.manager
        attach_approval_recorder(self.manager, self.core.record_provider_approval)
        self.manager.on_turn_end = self.core.finish_turn

    def type(self, *lines: str) -> None:
        for line in lines:
            self.bridge.call("type", text=line)

    def tick(self) -> None:
        """One agent loop iteration: poll, run, ship output and state."""
        self.core.poll_once()
        self.core.resume_pending_approvals()
        self.core.flush_output_once()
        self.core._flush_transport()

    def view(self) -> dict[str, Any]:
        view: dict[str, Any] = self.bridge.call("view")
        return view

    def row(self, content: str) -> list[str]:
        for line in self.view()["history"]:
            if line[CONTENT] == content:
                return list(line)
        raise AssertionError(f"{content!r} not in {self.view()['history']}")

    def session_id(self, index: int = 0) -> str:
        rows = self.db.query("SELECT session_id FROM sessions ORDER BY rowid")
        return str(rows[index]["session_id"])


@pytest.fixture
def bridge() -> Any:
    b = Bridge()
    yield b
    b.close()


@pytest.fixture
def env(tmp_path: Path, bridge: Bridge) -> Env:
    return Env(tmp_path, bridge)


def test_single_visible_sheet(env: Env) -> None:
    assert env.view()["sheets"] == ["_data", "Điều khiển"]


def test_web_app_claim_uses_configured_spreadsheet(bridge: Bridge) -> None:
    bridge.call("type", text="/projects")
    synced = bridge.call(
        "post", body={"action": "sync", "spreadsheet_id": "ignored-request-id"}
    )
    assert synced["success"]
    [command] = synced["commands"]
    body = {"action": "claim", "host_id": "h1", "command_id": command["command_id"]}
    claimed = bridge.call("post", body=body)
    assert claimed["success"]
    assert claimed["command"]["command_id"] == command["command_id"]
    assert bridge.call("post", body=body)["command"] is None


def test_new_then_prompt_round_trip(env: Env) -> None:
    env.type("/new proj-a claude api", "xin chao")  # both before the agent polls
    assert env.view()["input"] == ""
    assert env.row("xin chao")[STATUS] == "chờ"
    env.tick()
    assert env.row("xin chao")[STATUS] == "đang chạy"
    assert env.view()["sessions"] == [["> 1", "api", "claude", "chạy"]]

    env.claude.finish(env.session_id(), "chao ban")
    env.tick()
    assert env.row("xin chao")[STATUS:NOTE] == ["xong", "chao ban"]
    assert env.view()["sessions"] == [["> 1", "api", "claude", "rảnh"]]
    assert "Giờ máy A" in env.view()["header"]


def test_open_session_is_the_target(env: Env) -> None:
    env.type("/new proj-a claude one", "/new proj-a claude two")
    env.tick()
    first, second = env.session_id(0), env.session_id(1)
    env.type("/open 1", "cho session 1")
    # Output of the other session must neither move the target nor show up here.
    env.claude.emit(second, ProviderEvent(kind="text", text="noise"))
    env.tick()
    assert ("prompt", first, "cho session 1") in env.claude.calls
    assert env.view()["sessions"][0][0] == "> 1"
    assert "noise" not in json.dumps(env.view()["history"])


def test_double_trigger_dropped_but_repeat_allowed(env: Env) -> None:
    env.type("/new proj-a claude")
    env.type("tiep tuc")
    env.bridge.call("type", text="tiep tuc", repeat=True)  # immediate double fire
    env.type("tiep tuc")  # deliberate repeat later
    env.tick()
    assert len([c for c in env.claude.calls if c[0] == "prompt"]) == 2


def test_sheet_only_errors_are_immediate(env: Env) -> None:
    env.type("xin chao")
    assert env.row("xin chao")[STATUS] == "lỗi"
    env.type("/launch")
    assert "không hợp lệ" in env.row("/launch")[REPLY]
    env.type("/help")
    assert "/resume" in "".join(line[REPLY] for line in env.view()["history"])


def test_sample_command_and_note(env: Env) -> None:
    env.type("/new proj-a claude", "/review file config")
    env.tick()
    assert ("prompt", env.session_id(), "Review file config") in env.claude.calls
    env.bridge.call("note", row=4, value="ghi chu")  # newest row
    env.claude.finish(env.session_id(), "ok")
    env.tick()
    assert env.row("/review file config")[NOTE] == "ghi chu"


def test_long_reply_is_split_and_formula_stays_text(env: Env) -> None:
    env.type("/new proj-a claude", "=1+1")
    env.tick()
    env.claude.finish(env.session_id(), "\n".join(["x" * 90] * 40))
    env.tick()
    history = env.view()["history"]
    assert history[0][CONTENT] == "=1+1"
    assert len(history[0][REPLY]) <= 1000 and history[1][CONTENT] == ""


def test_provider_approval_is_visible_and_answerable(env: Env) -> None:
    env.type("/new proj-a claude", "xoa file")
    env.tick()
    sid = env.session_id()
    env.claude.handles[sid].status = ProviderStatus.PENDING_APPROVAL
    env.claude.emit(sid, ProviderEvent(kind="approval_request", text="rm a.txt", approval_id="7"))
    env.tick()
    assert "rm a.txt" in env.row("xoa file")[REPLY]
    assert env.view()["sessions"][0][3] == "chờ duyệt"

    hint = "nhập /ok hoặc /no vào F2"
    assert hint in env.view()["header"]
    env.type("/new proj-a claude other")
    env.tick()
    assert hint not in env.view()["header"]
    env.type("/open 1")
    assert hint in env.view()["header"]

    env.type("/ok")
    env.tick()
    assert ("approval", "7", "True") in env.claude.calls
    assert env.row("/ok")[STATUS] == "xong"
    assert hint not in env.view()["header"]


def test_approve_actions_gate_typed_commands(tmp_path: Path, bridge: Bridge) -> None:
    env = Env(tmp_path, bridge, approve_actions=["TERMINATE"])
    env.type("/new proj-a claude", "/end")
    env.tick()
    assert "chờ duyệt" in env.row("/end")[REPLY]
    assert not [c for c in env.claude.calls if c[0] == "close"]
    env.type("/ok")
    env.tick()
    env.tick()
    assert [c for c in env.claude.calls if c[0] == "close"]
    assert env.row("/end")[STATUS] == "xong"


def test_failed_new_restores_previous_session(env: Env) -> None:
    env.type("/new proj-a claude keep")
    env.tick()
    env.type("/new nope claude")
    env.tick()
    assert env.view()["sessions"] == [["> 1", "keep", "claude", "rảnh"]]
    assert "nope" in env.row("/new nope claude")[REPLY]


def test_end_resume_and_mode_ceiling(env: Env) -> None:
    env.type("/new proj-a claude", "/end")
    env.tick()
    assert env.view()["sessions"][0][3] == "đóng"
    env.type("/resume")
    env.tick()
    assert env.view()["sessions"][0][3] == "rảnh"
    env.type("/mode bypassPermissions")
    env.tick()
    assert env.row("/mode bypassPermissions")[STATUS] == "lỗi"
    env.type("/mode plan", "/status")
    env.tick()
    assert env.claude.calls[-1] == ("start", env.session_id(), "plan")
    assert "plan" in env.row("/status")[REPLY]


def test_revoked_project_cannot_resume(env: Env) -> None:
    env.type("/new proj-a claude", "/end")
    env.tick()
    env.db.execute("UPDATE projects SET allowed = 0")
    env.type("/resume")
    env.tick()
    assert "not whitelisted" in env.row("/resume")[REPLY]


def test_offline_keeps_state_and_resend_does_not_duplicate(env: Env) -> None:
    env.type("/new proj-a claude", "xin chao")
    env.tick()
    env.client.offline = True
    env.claude.finish(env.session_id(), "tra loi")
    env.tick()
    env.client.offline = False
    env.tick()
    assert env.row("xin chao")[STATUS:NOTE] == ["xong", "tra loi"]
    env.db.execute("UPDATE events SET synced = 0")  # response lost: resend all
    env.tick()
    assert env.row("xin chao")[REPLY] == "tra loi"


def test_purge_removes_old_history(env: Env) -> None:
    env.type("/new proj-a claude")
    env.tick()
    env.transport.purge_output_rows("2999-01-01T00:00:00+00:00")
    env.type("/open 1")
    assert env.view()["history"] == []


def test_setup_repairs_layout_and_keeps_history(tmp_path: Path, bridge: Bridge) -> None:
    env = Env(tmp_path, bridge)
    env.type("/help")
    before = bridge.call("view")["history"]
    bridge.call("cell", row=3, column=1, value="broken")

    env.transport.setup_layout()

    assert bridge.call("cell", row=3, column=1) == "#"
    assert bridge.call("view")["history"] == before


def _samples(bridge: Bridge) -> list[list[str]]:
    return [
        [bridge.call("cell", row=row, column=column) for column in range(13, 17)]
        for row in (19, 20)
    ]


@pytest.mark.parametrize(
    ("op", "args"), [("deleteRow", {"row": 6}), ("insertColumn", {"column": 3})]
)
def test_setup_keeps_samples_when_cells_shift(
    tmp_path: Path, bridge: Bridge, op: str, args: dict[str, int]
) -> None:
    env = Env(tmp_path, bridge)
    env.type("/help")
    history = bridge.call("view")["history"]
    for column, value in enumerate(["/fix", "Sửa lỗi", "Fix {noidung}", "=x"], start=13):
        bridge.call("cell", row=20, column=column, value=value)
    samples = _samples(bridge)
    bridge.call(op, **args)

    env.transport.setup_layout()

    assert _samples(bridge) == samples
    assert bridge.call("cell", row=18, column=13) == "Lệnh"
    assert bridge.call("view")["history"] == history


def test_setup_does_not_restore_deleted_sample(tmp_path: Path, bridge: Bridge) -> None:
    env = Env(tmp_path, bridge)
    for column in range(13, 17):
        bridge.call("cell", row=19, column=column, value="")
    env.transport.setup_layout()
    assert _samples(bridge)[0] == ["", "", "", ""]


def test_agent_setup_never_deletes_sheets(tmp_path: Path, bridge: Bridge) -> None:
    env = Env(tmp_path, bridge)
    bridge.call("addSheet", name="Sheet1")
    env.transport.setup_layout()
    assert "Sheet1" in bridge.call("view")["sheets"]


def test_setup_failure_does_not_raise(tmp_path: Path, bridge: Bridge) -> None:
    env = Env(tmp_path, bridge)
    env.client.offline = True
    env.transport.setup_layout()


def test_values_that_look_like_numbers_or_dates_survive(env: Env) -> None:
    env.type("/new proj-a claude", "1/2")
    env.tick()
    assert ("prompt", env.session_id(), "1/2") in env.claude.calls
    env.claude.finish(env.session_id(), "50%")
    env.tick()
    assert env.row("1/2")[REPLY] == "50%"
