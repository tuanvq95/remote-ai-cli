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
from remote_ai_cli.approval_manager import STATUS_APPROVED, STATUS_RESPONSE_UNCONFIRMED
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
    synced = bridge.call("post", body={"action": "sync", "spreadsheet_id": "ignored-request-id"})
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
    env.bridge.call("note", row=5, value="ghi chu")  # newest row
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
    approval_id = waiting(env, "7", "rm a.txt")
    env.tick()
    assert "rm a.txt" in env.row("xoa file")[REPLY]
    assert env.view()["sessions"][0][3] == "chờ duyệt"

    confirmation = f"/ok {approval_id}"
    assert approval_id in env.view()["hint"] and "rm a.txt" in env.view()["hint"]
    assert confirmation in env.view()["hintNote"]
    env.type("/new proj-a claude other")
    env.tick()
    assert env.view()["hint"] == env.view()["hintNote"] == ""
    env.type(confirmation)
    env.tick()
    assert "thuộc session khác" in env.row(confirmation)[REPLY]
    assert answered(env) == []
    env.type("/open 1")
    assert confirmation in env.view()["hintNote"]

    env.type(confirmation)
    env.tick()
    assert ("approval", "7", "True") in env.claude.calls
    assert env.row(confirmation)[STATUS] == "xong"
    assert env.view()["hint"] == env.view()["hintNote"] == ""


def test_approve_actions_gate_typed_commands(tmp_path: Path, bridge: Bridge) -> None:
    env = Env(tmp_path, bridge, approve_actions=["TERMINATE"])
    env.type("/new proj-a claude", "/end")
    env.tick()
    assert "chờ duyệt" in env.row("/end")[REPLY]
    assert not [c for c in env.claude.calls if c[0] == "close"]
    approval = env.db.one("SELECT approval_id FROM approvals WHERE status = 'PENDING'")
    assert approval is not None
    env.type(f"/ok {approval['approval_id']}")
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
    bridge.call("cell", row=4, column=1, value="broken")

    env.transport.setup_layout()

    assert bridge.call("cell", row=4, column=1) == "#"
    assert bridge.call("view")["history"] == before


def _samples(bridge: Bridge) -> list[list[str]]:
    return [
        [bridge.call("cell", row=row, column=column) for column in range(13, 17)] for row in (7, 8)
    ]


@pytest.mark.parametrize(
    ("op", "args"), [("deleteRow", {"row": 3}), ("insertColumn", {"column": 3})]
)
def test_setup_keeps_samples_when_cells_shift(
    tmp_path: Path, bridge: Bridge, op: str, args: dict[str, int]
) -> None:
    env = Env(tmp_path, bridge)
    env.type("/help")
    history = bridge.call("view")["history"]
    for column, value in enumerate(["/fix", "Sửa lỗi", "Fix {noidung}", "=x"], start=13):
        bridge.call("cell", row=8, column=column, value=value)
    samples = _samples(bridge)
    bridge.call(op, **args)

    env.transport.setup_layout()

    assert _samples(bridge) == samples
    assert bridge.call("cell", row=6, column=13) == "Lệnh"
    assert bridge.call("view")["history"] == history


def test_setup_moves_samples_from_the_previous_layout(env: Env) -> None:
    bridge = env.bridge
    for row in (5, 6, 7):  # this sheet: the old one had them at 17-20
        for column in range(13, 17):
            bridge.call("cell", row=row, column=column, value="")
    old = [["LỆNH MẪU (sửa được)"], ["Lệnh", "Mô tả", "Claude", "Codex"], ["/cu", "Cũ", "c", "x"]]
    for row, line in enumerate(old, start=17):
        for column, value in enumerate(line, start=13):
            bridge.call("cell", row=row, column=column, value=value)

    env.transport.setup_layout()

    assert env.view()["samples"] == [["LỆNH MẪU (sửa được)", "", "", ""], old[1], old[2]]


def test_setup_does_not_restore_deleted_sample(tmp_path: Path, bridge: Bridge) -> None:
    env = Env(tmp_path, bridge)
    for column in range(13, 17):
        bridge.call("cell", row=7, column=column, value="")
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


# --- S7: pickers, frozen rows, session switching --------------------------------


def two_projects(tmp_path: Path, bridge: Bridge) -> Env:
    projects = [{"project_id": p, "working_dir": str(tmp_path)} for p in ("proj-a", "proj-b")]
    env = Env(tmp_path, bridge)
    env.core.cfg.agent.projects = AgentConfig(projects=projects).projects
    ProjectRegistry(env.core.cfg, env.db).sync()
    env.core.mirror_projects()
    env.tick()
    return env


def history_text(env: Env) -> list[str]:
    return [line[CONTENT] for line in env.view()["history"]]


def test_frozen_rows_and_grouped_commands(env: Env) -> None:
    view = env.view()
    assert view["frozenRows"] == 4
    assert view["commands"][0] == ["TRA CỨU", "SESSION", "LƯỢT CHẠY", "DUYỆT · NGỮ CẢNH", "MẪU"]
    assert view["commands"][1] == ["/help", "/new", "/stop", "/ok · /no", "/review"]
    listed = {
        name for row in view["commands"][1:] for cell in row[:4] for name in cell.split(" · ")
    }
    assert len(listed - {""}) == 15
    assert view["samples"][0][0] == "LỆNH MẪU (sửa được)"
    assert view["samples"][2][0] == "/review"


def test_pickers_filter_and_switch_history(tmp_path: Path, bridge: Bridge) -> None:
    env = two_projects(tmp_path, bridge)
    assert env.view()["projectChoices"] == ["Tất cả", "proj-a", "proj-b"]
    env.type("/new proj-a claude same", "cua a1")
    env.type("/new proj-b claude b", "cua b")
    env.type("/new proj-a claude same", "cua a2")
    env.tick()
    assert env.view()["sessionChoices"] == [
        "1 · same · claude",
        "2 · b · claude",
        "3 · same · claude",
    ]

    env.bridge.call("pick", row=1, value="proj-b")
    view = env.view()
    assert view["session"] == "2 · b · claude"
    assert view["sessions"] == [["> 2", "b", "claude", "chạy"]]
    assert history_text(env) == ["cua b", "/new proj-b claude b"]

    env.bridge.call("pick", row=1, value="proj-a")  # most recently used wins
    assert env.view()["session"] == "3 · same · claude"
    env.bridge.call("pick", row=2, value="1 · same · claude")  # twin title
    assert history_text(env) == ["cua a1", "/new proj-a claude same"]

    env.type("/open 2")  # outside the filter: the filter follows
    assert env.view()["project"] == "proj-b"
    assert env.view()["session"] == "2 · b · claude"


@pytest.mark.parametrize("row,value", [(1, ""), (1, "nope"), (2, ""), (2, "99 · x"), (2, "abc")])
def test_unusable_picker_value_is_redrawn(
    tmp_path: Path, bridge: Bridge, row: int, value: str
) -> None:
    env = two_projects(tmp_path, bridge)
    env.type("/new proj-a claude one", "hello")
    env.tick()
    before = env.view()
    env.bridge.call("pick", row=row, value=value)
    after = env.view()
    for key in ("project", "session", "history"):
        assert after[key] == before[key]


def test_project_without_session_shows_nothing(tmp_path: Path, bridge: Bridge) -> None:
    env = two_projects(tmp_path, bridge)
    env.type("/new proj-a claude one", "hello")
    env.tick()
    env.bridge.call("pick", row=1, value="proj-b")
    view = env.view()
    assert (view["project"], view["session"]) == ("proj-b", "")
    assert view["sessions"] == [] and view["history"] == []
    env.bridge.call("pick", row=1, value="Tất cả")
    assert len(env.view()["sessions"]) == 1


def test_removed_project_leaves_the_picker(tmp_path: Path, bridge: Bridge) -> None:
    env = two_projects(tmp_path, bridge)
    env.type("/new proj-b claude gone")
    env.tick()
    env.bridge.call("pick", row=1, value="proj-b")
    env.db.execute("UPDATE projects SET allowed = 0 WHERE project_id = 'proj-b'")
    env.core.mirror_projects()
    env.tick()
    view = env.view()
    assert view["projectChoices"] == ["Tất cả", "proj-a"]
    assert view["project"] == "Tất cả" and len(view["sessions"]) == 1


def test_project_list_survives_a_failed_send(tmp_path: Path, bridge: Bridge) -> None:
    env = Env(tmp_path, bridge)
    env.client.offline = True
    env.core.mirror_projects()
    env.transport.flush_pending()
    env.client.offline = False
    env.transport.flush_pending()
    assert env.view()["projectChoices"] == ["Tất cả", "proj-a"]


@pytest.mark.parametrize("extra,hidden", [(8, 0), (9, 1)])
def test_history_keeps_nine_and_says_what_is_hidden(env: Env, extra: int, hidden: int) -> None:
    env.type("/new proj-a claude")  # the first of the session's commands
    env.tick()
    env.type(*[f"p{i}" for i in range(extra)])
    lines = history_text(env)
    assert len(lines) == 9 + hidden
    assert ("còn 1 lệnh cũ hơn" in lines[-1]) is bool(hidden)


# --- approvals shown on the sheet, tool lines, CLI commands ----------------------


def waiting(env: Env, provider_request_id: str, text: str) -> str:
    sid = env.session_id()
    env.claude.handles[sid].status = ProviderStatus.PENDING_APPROVAL
    request = ProviderEvent(kind="approval_request", text=text, approval_id=provider_request_id)
    env.claude.emit(sid, request)
    row = env.db.one(
        "SELECT approval_id FROM approvals WHERE session_id = ? AND provider_approval_id = ?",
        (sid, provider_request_id),
    )
    assert row is not None
    return str(row["approval_id"])


def answered(env: Env) -> list[str]:
    return [c[1] for c in env.claude.calls if c[0] == "approval"]


def test_bare_confirmation_cannot_approve_request(env: Env) -> None:
    env.type("/new proj-a claude", "viec")
    env.tick()
    waiting(env, "r1", "Read: a.txt")
    env.tick()
    env.type("/ok")
    env.tick()
    assert answered(env) == []
    assert env.row("/ok")[STATUS] == "lỗi"


def test_approval_id_must_come_from_the_edit_event(env: Env) -> None:
    env.type("/new proj-a claude", "viec")
    env.tick()
    approval_id = waiting(env, "r1", "Read: a.txt")
    env.tick()
    confirmation = f"/ok {approval_id}"
    env.bridge.call("type", text=confirmation, omitEventValue=True)
    env.tick()
    assert answered(env) == []
    assert env.row(confirmation)[STATUS] == "lỗi"


def test_ok_follows_the_request_that_was_shown(env: Env) -> None:
    env.manager.on_approvals_void = env.core.void_provider_approvals
    env.type("/new proj-a claude", "viec")
    env.tick()
    first_id = waiting(env, "r1", "Bash: first")
    waiting(env, "r2", "Bash: second")
    env.tick()
    confirmation = f"/ok {first_id}"
    env.type(confirmation)  # the sheet queues r1 ...
    env.claude.emit(env.session_id(), ProviderEvent("approval_cancelled", "", approval_id="r1"))
    env.tick()  # ... which is gone by the time machine A reads the line
    assert answered(env) == []
    assert "hết hiệu lực" in env.row(confirmation)[REPLY]


def test_delayed_edit_cannot_confirm_the_next_request(env: Env) -> None:
    env.manager.on_approvals_void = env.core.void_provider_approvals
    env.type("/new proj-a claude", "viec")
    env.tick()
    first_id = waiting(env, "r1", "Read: first.txt")
    second_id = waiting(env, "r2", "Read: second.txt")
    env.tick()
    confirmation = f"/ok {first_id}"
    assert confirmation in env.view()["hintNote"]

    env.claude.emit(env.session_id(), ProviderEvent("approval_cancelled", "", approval_id="r1"))
    env.tick()  # the Sheet renders r2 before the input event for r1 is delivered
    assert second_id in env.view()["hintNote"] and first_id not in env.view()["hintNote"]
    env.type(confirmation)
    env.tick()
    assert answered(env) == []
    assert env.row(confirmation)[STATUS] == "lỗi"

    rejection = f"/no {second_id} fixture reason"
    env.type(rejection)
    env.tick()
    assert ("approval", "r2", "False") in env.claude.calls
    assert env.row(rejection)[STATUS] == "xong"
    assert env.view()["hintNote"] == ""


@pytest.mark.parametrize("request_text", ["Bash: echo hi\nrm -rf x", "Bash: " + "a" * 200])
def test_hint_says_when_it_is_cut(env: Env, request_text: str) -> None:
    env.type("/new proj-a claude", "viec")
    env.tick()
    waiting(env, "r1", request_text)
    env.tick()
    assert "CÒN NỮA" in env.view()["hint"]
    assert request_text in env.view()["hintNote"]


def test_pending_request_details_remain_after_prompt_leaves_history(env: Env) -> None:
    env.type("/new proj-a claude", "viec")
    env.tick()
    request_text = "Read: first.txt\nRead: second.txt"
    approval_id = waiting(env, "r1", request_text)
    env.tick()
    env.type(*(f"queued {index}" for index in range(9)))
    assert "viec" not in history_text(env)
    assert request_text in env.view()["hintNote"]
    assert f"/ok {approval_id}" in env.view()["hintNote"]


@pytest.mark.parametrize("decision", [STATUS_APPROVED, STATUS_RESPONSE_UNCONFIRMED])
def test_restart_restores_a_final_decision_the_sheet_missed(env: Env, decision: str) -> None:
    env.type("/new proj-a claude", "viec")
    env.tick()
    approval_id = waiting(env, "r1", "Read: fixture.txt")
    env.tick()
    assert approval_id in env.view()["hintNote"]

    # A crash after the local commit loses the unsent mirror and the provider.
    assert env.core.approvals.begin_decision(approval_id, STATUS_APPROVED) is not None
    assert env.core.approvals.finish_response(approval_id, decision, "user") == decision
    restarted_transport = AppsScriptTransport(env.client, "h1")
    restarted = AgentCore(env.core.cfg, restarted_transport, env.db)
    restarted._reconcile_boot()

    env.client.offline = True
    restarted.poll_once()
    assert approval_id in env.view()["hintNote"]
    env.client.offline = False
    restarted.poll_once()

    assert env.view()["hintNote"] == ""
    assert restarted.approvals.get(approval_id)["status"] == decision
    assert answered(env) == []


def test_prompt_while_waiting_keeps_waiting_status(env: Env) -> None:
    env.type("/new proj-a claude", "viec")
    env.tick()
    waiting(env, "r1", "Bash: x")
    env.type("them")
    env.tick()
    assert env.view()["sessions"][0][3] == "chờ duyệt"


def test_tool_lines_reach_the_reply_column(env: Env) -> None:
    env.type("/new proj-a claude", "viec")
    env.tick()
    env.claude.emit(env.session_id(), ProviderEvent(kind="tool", text="▸ Bash: npm test"))
    env.tick()
    assert "▸ Bash: npm test" in env.row("viec")[REPLY]


def test_clear_starts_a_new_conversation(env: Env) -> None:
    env.type("/new proj-a claude", "viec")
    env.tick()
    sid = env.session_id()
    env.claude.finish(sid, "xong")
    env.tick()
    env.type("/clear")
    env.tick()
    assert ("close", sid) in env.claude.calls
    assert env.claude.handles[sid].provider_session_id == f"p-{sid}"  # not a resume id
    assert env.row("/clear")[STATUS] == "xong"
    assert env.row("viec")[REPLY] == "xong"  # history on the sheet stays


@pytest.mark.parametrize("typed", ["/compact", "/context", "/model opus"])
def test_cli_command_is_answered_on_its_own_line(env: Env, typed: str) -> None:
    env.type("/new proj-a claude")
    env.tick()
    env.type(typed)
    env.tick()
    assert ("prompt", env.session_id(), typed) in env.claude.calls
    env.claude.finish(env.session_id(), "tra loi")
    env.tick()
    assert env.row(typed)[STATUS:NOTE] == ["xong", "tra loi"]
