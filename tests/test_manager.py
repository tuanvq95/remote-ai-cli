"""Tests for the manager window: its logic, and the agent's side of it."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from fakes import FakeTransport, remote_cmd
from remote_ai_cli import manager as manager_module
from remote_ai_cli.agent_core import META_LAST_SYNC, META_READY, AgentCore
from remote_ai_cli.agent_lock import AgentLock, is_held
from remote_ai_cli.claude_history import ClaudeHistory, open_sessions
from remote_ai_cli.claude_limits import Limit, LimitsError, parse_limits, read_limits
from remote_ai_cli.config import AgentConfig, AppConfig, HostConfig, LoggingConfig, PollingConfig
from remote_ai_cli.db import Database
from remote_ai_cli.manager import EXISTING, Manager, ManagerError
from remote_ai_cli.project_list import SetupError, add_projects, load_agent_section, remove_project
from remote_ai_cli.providers.base import ProviderSession, ProviderStatus
from remote_ai_cli.session_manager import SessionManager

OLD = "11111111-aaaa-bbbb-cccc-000000000001"
CONFIG = """\
host:
  id: h1
agent:
  # the only source of the list
  projects: []
  # projects:
  #   - project_id: example
  project_root_dirs: []
  approve_actions: [CREATE_SESSION, TERMINATE]
"""


class Provider:
    name = "claude"

    def __init__(self) -> None:
        self.resumed: list[str | None] = []
        self.calls: list[str] = []
        self.broken = ""

    def start(
        self, session_id: str, cwd: str, resume: str | None = None, mode: str = ""
    ) -> ProviderSession:
        self.resumed.append(resume)
        handle = ProviderSession(session_id, self.name, cwd)
        handle.status = ProviderStatus.ERROR if self.broken else ProviderStatus.IDLE
        handle.last_error = self.broken
        return handle

    def interrupt(self, session: ProviderSession) -> None:
        self.calls.append("interrupt")

    def close(self, session: ProviderSession) -> None:
        self.calls.append("close")

    def on_event(self, session: ProviderSession, callback: object) -> None:
        pass


def make_core(root: Path, transport: FakeTransport, provider: Provider) -> AgentCore:
    cfg = AppConfig(
        host=HostConfig(id="h1", name="test"),
        polling=PollingConfig(),
        logging=LoggingConfig(),
        agent=AgentConfig(approve_actions=["CREATE_SESSION", "TERMINATE"]),
    )
    db = Database(root / "data" / "agent.sqlite")
    core = AgentCore(cfg=cfg, transport=transport, db=db)
    core.manager = SessionManager(cfg, db, {"claude": provider}, on_event=core.emit_event)  # type: ignore[dict-item]
    return core


@pytest.fixture
def work(tmp_path: Path) -> Path:
    folder = tmp_path / "work" / "shop"
    folder.mkdir(parents=True)
    return folder


def write_history(root: Path, cwd: Path, *extra: dict[str, Any], session: str = OLD) -> Path:
    folder = root / "claude" / "projects" / "any-name"
    folder.mkdir(parents=True, exist_ok=True)
    usage = {
        "input_tokens": 10,
        "cache_creation_input_tokens": 90,
        "cache_read_input_tokens": 1000,
        "output_tokens": 5,
    }
    today = datetime.now(UTC).isoformat()
    records: list[dict[str, Any]] = [
        {"type": "user", "isMeta": True, "message": {"content": "meta"}, "cwd": str(cwd)},
        {"type": "user", "message": {"content": [{"type": "text", "text": "Sửa lỗi đăng nhập"}]}},
        # One answer, stored as two lines.
        {"type": "assistant", "timestamp": today, "message": {"id": "m1", "usage": usage}},
        {"type": "assistant", "timestamp": today, "message": {"id": "m1", "usage": usage}},
        *extra,
    ]
    path = folder / f"{session}.jsonl"
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", "utf-8")
    return path


class Setup:
    """A manager and a real agent loop over the same files."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.scripts: list[list[str]] = []
        self.elsewhere: set[str] = set()
        (root / "config.yaml").write_text(CONFIG, "utf-8")
        self.provider = Provider()
        self.transport = FakeTransport()
        self.core = make_core(root, self.transport, self.provider)
        self.manager = Manager(
            root,
            ClaudeHistory(root / "claude" / "projects"),
            run_powershell=lambda args: self.scripts.append(args) or "",  # type: ignore[func-returns-value]
            open_elsewhere=lambda: self.elsewhere,
        )
        self.lock = AgentLock(root / "data" / "agent.lock")
        self._stop = threading.Event()
        self._loop: threading.Thread | None = None

    def allow(self, project_id: str, folder: Path) -> None:
        self.core.db.execute(
            "INSERT INTO projects (project_id, host_id, name, working_dir, allowed) "
            "VALUES (?, 'h1', '', ?, 1)",
            (project_id, str(folder)),
        )

    def run_agent(self) -> None:
        assert self.lock.acquire()
        self.core.heartbeat()
        self.core.db.set_meta(META_READY, datetime.now(UTC).isoformat())

        def loop() -> None:
            while not self._stop.is_set():
                self.core.run_local_commands()
                time.sleep(0.02)

        self._loop = threading.Thread(target=loop)
        self._loop.start()

    def close(self) -> None:
        self._stop.set()
        if self._loop is not None:
            self._loop.join()
        self.lock.release()
        self.core.db.close()
        self.manager.db.close()


@pytest.fixture
def setup(tmp_path: Path) -> Iterator[Setup]:
    s = Setup(tmp_path)
    yield s
    s.close()


# --- is the agent running --------------------------------------------------------


def test_lock_ends_with_its_process(tmp_path: Path) -> None:
    path = tmp_path / "data" / "agent.lock"
    code = (
        "import sys, time; from pathlib import Path; "
        "from remote_ai_cli.agent_lock import AgentLock; "
        "lock = AgentLock(Path(sys.argv[1])); print(lock.acquire(), flush=True); time.sleep(60)"
    )
    other = subprocess.Popen([sys.executable, "-c", code, str(path)], stdout=subprocess.PIPE)
    try:
        assert other.stdout is not None
        assert other.stdout.readline().strip() == b"True"
        assert is_held(path)
        assert not AgentLock(path).acquire()
    finally:
        # A venv's python.exe starts the real one as a child.
        subprocess.run(["taskkill", "/PID", str(other.pid), "/T", "/F"], capture_output=True)
        other.wait()
    assert AgentLock(path).acquire(wait_seconds=5)


def test_state_follows_the_agent(setup: Setup) -> None:
    manager, db = setup.manager, setup.core.db
    assert manager.state().kind == "stopped"
    assert setup.lock.acquire()
    assert manager.state().kind == "starting"
    now = datetime.now(UTC)
    db.set_meta(META_READY, now.isoformat())
    assert manager.state().kind == "running"
    db.set_meta(META_READY, (now - timedelta(hours=2)).isoformat())
    db.set_meta(META_LAST_SYNC, (now - timedelta(hours=1)).isoformat())
    assert manager.state().kind == "offline"
    db.set_meta(META_LAST_SYNC, now.isoformat())
    assert manager.state().kind == "running"


def test_a_crashing_agent_is_starting_and_says_why(setup: Setup) -> None:
    setup.manager.log_file.parent.mkdir()
    setup.manager.log_file.write_text("2027-01-02 15:00:00 ERROR   __main__: Sai mã\n", "utf-8")
    assert setup.lock.acquire()
    assert "Sai mã" in setup.manager.state().detail
    setup.lock.release()  # the watchdog waits 5 s before it tries again
    assert setup.manager.state().kind == "starting"
    setup.manager.stop()
    assert setup.manager.state().kind == "stopped"


def test_start_stops_what_is_left_first(setup: Setup) -> None:
    setup.manager.start()
    assert Path(setup.scripts[0][1]).name == "stop-agent.ps1"
    assert "Start-ScheduledTask" in setup.scripts[1][1]
    assert setup.manager.state().kind == "starting"


def test_a_poll_is_recorded_only_when_it_worked(setup: Setup) -> None:
    setup.transport.offline = True
    setup.core.poll_once()
    assert setup.core.db.get_meta(META_LAST_SYNC) == ""
    setup.transport.offline = False
    setup.core.poll_once()
    assert setup.core.db.get_meta(META_LAST_SYNC)


# --- projects --------------------------------------------------------------------


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_projects_come_and_go_and_comments_stay(tmp_path: Path, newline: str) -> None:
    config = tmp_path / "config.yaml"
    original = CONFIG.replace("\n", newline).encode()
    config.write_bytes(original)
    items = [{"project_id": i, "name": f"{i}'s", "working_dir": f"C:\\{i}"} for i in "abc"]
    add_projects(config, items)
    for gone, left in (("b", ["a", "c"]), ("c", ["a"]), ("x", ["a"])):
        remove_project(config, gone)
        assert [p["project_id"] for p in load_agent_section(config)["projects"]] == left
    remove_project(config, "a")
    assert config.read_bytes() == original


def test_a_list_it_cannot_edit_is_left_alone(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    text = "agent:\n  projects: [{project_id: a, working_dir: 'C:\\a'}]\n"
    config.write_text(text, "utf-8")
    with pytest.raises(SetupError, match=r"config\.yaml"):
        remove_project(config, "a")
    assert config.read_text("utf-8") == text


def test_changed_projects_wait_for_a_restart(setup: Setup, work: Path) -> None:
    assert not setup.manager.needs_restart()
    assert setup.manager.add_project(str(work)) == "shop"
    assert [(p.project_id, p.active) for p in setup.manager.projects()] == [("shop", False)]
    assert setup.manager.needs_restart()
    setup.allow("shop", work)  # what the agent does when it starts
    assert setup.manager.projects()[0].active
    assert not setup.manager.needs_restart()
    with pytest.raises(ManagerError, match="đã có"):
        setup.manager.add_project(str(work))
    setup.manager.remove_project("shop")
    assert setup.manager.projects() == []
    assert setup.manager.needs_restart()


# --- sessions --------------------------------------------------------------------


def test_session_life_from_the_window(setup: Setup, work: Path) -> None:
    setup.manager.add_project(str(work))
    setup.allow("shop", work)
    setup.run_agent()
    manager = setup.manager

    manager.new_session("shop", "claude", "Việc mới")
    (session,) = manager.sessions()
    assert (session.title, session.project_id, session.status) == ("Việc mới", "shop", "IDLE")
    manager.interrupt(session)
    manager.close_session(session)
    assert manager.sessions()[0].status == "CLOSED"
    manager.continue_session(manager.sessions()[0])
    assert manager.sessions()[0].status == "IDLE"
    assert setup.provider.calls == ["interrupt", "close"]
    # Nothing waits for an approval, and the sheet hears of no such command.
    assert setup.core.db.query("SELECT * FROM approvals") == []
    assert setup.transport.finished == [(None, "DONE", "")] * 4
    assert setup.core.db.query("SELECT * FROM events WHERE command_id != ''") == []

    with pytest.raises(ManagerError, match="chưa cài"):
        manager.new_session("shop", "codex", "")


def test_existing_session_is_continued_once(setup: Setup, work: Path) -> None:
    setup.manager.add_project(str(work))
    setup.allow("shop", work)
    write_history(setup.root, work)
    setup.run_agent()
    (found,) = setup.manager.sessions()
    assert (found.status, found.title, found.project_id) == (EXISTING, "Sửa lỗi đăng nhập", "shop")

    setup.manager.continue_session(found)
    (session,) = setup.manager.sessions()  # no longer listed twice
    assert (session.status, session.title) == ("IDLE", "Sửa lỗi đăng nhập")
    assert setup.provider.resumed == [OLD]


def test_failed_continue_leaves_nothing_behind(setup: Setup, work: Path) -> None:
    setup.manager.add_project(str(work))
    setup.allow("shop", work)
    write_history(setup.root, work)
    setup.provider.broken = "No conversation found"
    setup.run_agent()
    with pytest.raises(ManagerError, match="No conversation found"):
        setup.manager.continue_session(setup.manager.sessions()[0])
    assert [s.status for s in setup.manager.sessions()] == [EXISTING]


def test_only_sessions_of_the_projects_are_listed(setup: Setup, work: Path) -> None:
    setup.manager.add_project(str(work))
    write_history(setup.root, work.parent, session="of-another-folder")
    path = write_history(setup.root, work)
    assert [s.session_id for s in setup.manager.sessions()] == [OLD]
    assert setup.manager.sessions()[0].in_use  # written to just now
    old = time.time() - 3600
    os.utime(path, (old, old))
    assert not setup.manager.sessions()[0].in_use
    setup.elsewhere = {OLD}
    assert setup.manager.sessions()[0].in_use


def test_open_sessions_reads_no_key_files(tmp_path: Path) -> None:
    (tmp_path / "1.json").write_text('{"sessionId": "a"}', "utf-8")
    (tmp_path / "2.json").write_text("half writ", "utf-8")
    (tmp_path / "1.x.key").write_text('{"sessionId": "secret"}', "utf-8")
    assert open_sessions(tmp_path) == {"a"}


def test_nothing_is_sent_to_an_agent_that_is_off(setup: Setup) -> None:
    with pytest.raises(ManagerError, match="chưa chạy"):
        setup.manager.new_session("shop", "claude", "")
    assert setup.core.db.query("SELECT * FROM commands") == []


def test_unanswered_command_is_cancelled(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager_module, "COMMAND_TIMEOUT_SECONDS", 0.1)
    assert setup.lock.acquire()
    setup.core.db.set_meta(META_READY, datetime.now(UTC).isoformat())
    with pytest.raises(ManagerError, match="đã được hủy"):
        setup.manager.new_session("shop", "claude", "")
    assert setup.core.run_local_commands() == 0


def test_command_left_by_the_last_run_never_runs(setup: Setup) -> None:
    setup.manager.commands.add_local("x", "h1", "", "PING", {})
    setup.core._reconcile_boot()
    assert setup.core.run_local_commands() == 0
    row = setup.core.db.one("SELECT status FROM commands")
    assert row is not None and row["status"] == "FAILED"


def test_a_client_cannot_pass_for_the_window(setup: Setup, work: Path) -> None:
    """Same id prefix and action, but it came through the sheet."""
    setup.allow("shop", work)
    payload = {"project_id": "shop", "provider": "claude", "provider_session_id": OLD}
    setup.transport.commands = [
        remote_cmd("ADOPT_SESSION", payload, command_id="local-1"),
        remote_cmd("CREATE_SESSION", payload, command_id="local-2"),
    ]
    setup.core.poll_once()
    rows = setup.core.db.query("SELECT status FROM commands ORDER BY command_id")
    assert [r["status"] for r in rows] == ["FAILED", "WAITING_APPROVAL"]
    assert setup.provider.resumed == []


# --- usage -----------------------------------------------------------------------


def test_usage_counts_each_answer_once(setup: Setup, work: Path) -> None:
    setup.manager.add_project(str(work))
    long_ago = "2020-01-05T12:00:00Z"
    old = {"type": "assistant", "timestamp": long_ago, "message": {"id": "m0", "usage": {}}}
    old["message"]["usage"] = {"output_tokens": 7}  # type: ignore[index]
    path = write_history(setup.root, work, old, {"type": "ai-title", "aiTitle": "Đăng nhập"})
    # A fork repeats the answers of the session it came from.
    write_history(setup.root, work.parent, session="fork")
    helper = path.with_suffix("") / "subagents" / "agent-1.jsonl"
    helper.parent.mkdir(parents=True)
    record = {"type": "assistant", "timestamp": datetime.now(UTC).isoformat()}
    usage = {"input_tokens": 1, "output_tokens": 2}
    helper.write_text(json.dumps({**record, "message": {"id": "m2", "usage": usage}}), "utf-8")

    def rows(by: str, days: int | None) -> list[tuple[str, int, int, int, int]]:
        found = setup.manager.usage(by, days)
        return [(r.label, r.replies, r.fresh, r.output, r.cached) for r in found]

    today = date.today().isoformat()
    assert rows("Ngày", 1) == [(today, 2, 101, 7, 1000)]
    assert rows("Ngày", None) == [(today, 2, 101, 7, 1000), ("2020-01-05", 1, 0, 7, 0)]
    assert sum(r[1] for r in rows("Dự án", None)) == 3
    by_session = rows("Session", None)
    assert sum(r[1] for r in by_session) == 3
    assert any(r[0].startswith("Đăng nhập") for r in by_session)


def test_changed_history_is_read_again(tmp_path: Path, work: Path) -> None:
    path = write_history(tmp_path, work)
    history = ClaudeHistory(tmp_path / "claude" / "projects")
    assert history.read()[0].title == "Sửa lỗi đăng nhập"
    with path.open("a", encoding="utf-8") as file:
        file.write('{"type": "ai-title", "aiTitle": "Tên mới"}\n{"half": ')
    assert history.read()[0].title == "Tên mới"
    path.unlink()
    assert history.read() == []


# --- the window ------------------------------------------------------------------


@pytest.fixture
def window(setup: Setup, work: Path) -> Iterator[tuple[Any, Callable[[Callable[[], bool]], None]]]:
    tk = pytest.importorskip("tkinter")
    from remote_ai_cli.manager_window import ManagerWindow

    setup.manager.add_project(str(work))
    setup.allow("shop", work)
    write_history(setup.root, work)
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no screen")
    root.withdraw()
    view = ManagerWindow(root, setup.manager)

    def wait(condition: Callable[[], bool]) -> None:
        deadline = time.monotonic() + 10
        while not condition():
            assert time.monotonic() < deadline
            root.update()
            time.sleep(0.01)

    yield view, wait
    while view._reading:
        root.update()
    root.destroy()


def enabled(button: Any) -> bool:
    return not button.instate(["disabled"])


def test_window_offers_only_what_is_possible(setup: Setup, window: Any) -> None:
    view, wait = window
    wait(lambda: OLD in view.sessions)
    view.session_table.tree.selection_set(OLD)
    view._update_buttons()
    assert "Đã tắt" in view.state_label.cget("text")
    assert enabled(view.start_button) and not enabled(view.stop_button)
    assert not enabled(view.continue_button)

    setup.run_agent()
    view.refresh()
    wait(lambda: enabled(view.continue_button))
    assert "Đang chạy" in view.state_label.cget("text")
    assert not enabled(view.start_button) and not enabled(view.end_button)
    assert view.session_table.selected() == OLD  # kept when filled again


def test_window_shows_what_went_wrong(
    setup: Setup, window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    view, wait = window
    shown: list[str] = []
    monkeypatch.setattr(
        "remote_ai_cli.manager_window.messagebox.showerror",
        lambda _, text, **__: shown.append(text),
    )

    def fail() -> None:
        raise ManagerError("Hỏng rồi")

    view._act("Đang thử", "Xong", fail)
    assert not enabled(view.start_button)  # one action at a time
    wait(lambda: bool(shown))
    assert shown == ["Hỏng rồi"]
    assert enabled(view.start_button)


# --- plan limits -------------------------------------------------------------------


def limits_answer(**body: Any) -> str:
    response = {"subtype": "success", "request_id": "limits", "response": body}
    return json.dumps({"type": "control_response", "response": response})


def test_limits_are_read_from_the_cli_answer() -> None:
    reset = "2027-01-02T19:20:00+00:00"
    answer = limits_answer(
        rate_limits_available=True,
        rate_limits={
            "five_hour": {"utilization": 8, "resets_at": reset},
            "seven_day": {"utilization": 0, "resets_at": None},
            "seven_day_opus": None,
        },
    )
    assert parse_limits(f'not json\n{{"type": "system"}}\n{answer}\n') == [
        Limit("5 giờ", 8, datetime.fromisoformat(reset)),
        Limit("Tuần", 0, None),
    ]


@pytest.mark.parametrize(
    "output,message",
    [
        ("", "Chưa đọc được"),
        (limits_answer(rate_limits_available=True, rate_limits=None), "Chưa đọc được"),
        (limits_answer(rate_limits_available=False, rate_limits=None), "không có hạn mức"),
        (
            json.dumps({"type": "control_response", "response": {"subtype": "error"}}),
            "Cập nhật Claude",
        ),
    ],
)
def test_missing_limits_say_why(output: str, message: str) -> None:
    with pytest.raises(LimitsError, match=message):
        parse_limits(output)


def test_a_silent_cli_is_stopped(tmp_path: Path) -> None:
    script = tmp_path / "claude.cmd"
    script.write_text(f'@"{sys.executable}" -c "import time; time.sleep(60)"\n', "utf-8")
    begun = time.monotonic()
    with pytest.raises(LimitsError, match="Chưa đọc được"):
        read_limits(str(script), timeout=1)
    assert time.monotonic() - begun < 20


def test_a_missing_cli_is_named(tmp_path: Path) -> None:
    with pytest.raises(LimitsError, match="Không tìm thấy Claude"):
        read_limits(str(tmp_path / "gone.exe"))


def test_reset_time_in_words() -> None:
    pytest.importorskip("tkinter")
    from remote_ai_cli.manager_window import _reset_text

    now = datetime(2027, 1, 2, 21, 30).astimezone()
    assert _reset_text(None, now) == "Chưa dùng trong kỳ này"
    for after, text in (
        (timedelta(seconds=-5), "Vừa reset"),
        (timedelta(minutes=12), "Reset lúc 21:42 hôm nay (còn 12 phút)"),
        (timedelta(hours=4, minutes=50), "Reset lúc 02:20 ngày mai (còn 4 giờ 50 phút)"),
        (
            timedelta(days=6, hours=15, minutes=30),
            "Reset lúc 13:00 Thứ Bảy 09/01 (còn 6 ngày 15 giờ)",
        ),
    ):
        assert _reset_text(now + after, now) == text


def test_limits_are_asked_only_on_their_tab_and_not_every_refresh(
    setup: Setup, window: Any
) -> None:
    view, wait = window
    asked: list[str] = []
    reset = datetime.now(UTC) + timedelta(hours=2)

    def answer(exe: str) -> list[Limit]:
        asked.append(exe)
        return [Limit("5 giờ", 8, reset), Limit("Tuần", 9, None)]

    setup.manager._read_limits = answer
    wait(lambda: not view._reading)
    assert asked == []
    view.tabs.select(view.usage_tab)
    wait(lambda: "Reset lúc" in view.limits_label.cget("text"))
    assert "5 giờ: đã dùng 8%" in view.limits_label.cget("text")
    for _ in range(3):
        view.refresh()
        wait(lambda: not view._reading)
    assert asked == [""]


def test_failed_limits_are_explained(setup: Setup, window: Any) -> None:
    view, wait = window

    def fail(_: str) -> list[Limit]:
        raise LimitsError("Không tìm thấy Claude")

    setup.manager._read_limits = fail
    view.tabs.select(view.usage_tab)
    wait(lambda: "Không tìm thấy Claude" in view.limits_label.cget("text"))


def test_window_icon_is_a_real_icon(window: Any) -> None:
    from remote_ai_cli.manager_window import ICON

    view, _ = window
    view.root.iconbitmap(default=str(ICON))  # raises when Tk cannot read it


def test_a_project_listed_twice_is_shown_once(setup: Setup) -> None:
    setup.manager.config_file.write_text(
        "agent:\n  projects:\n"
        "    - {project_id: a, working_dir: 'C:\\one'}\n"
        "    - {project_id: a, working_dir: 'C:\\two'}\n",
        "utf-8",
    )
    assert [(p.project_id, p.working_dir) for p in setup.manager.projects()] == [("a", "C:\\two")]


def test_window_survives_a_result_it_cannot_show(
    setup: Setup, window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    view, wait = window
    wait(lambda: not view._reading)

    def broken(*_: object) -> None:
        raise RuntimeError("hỏng")

    with monkeypatch.context() as patch:
        patch.setattr(view, "_show", broken)
        view.refresh()
        wait(lambda: "hỏng" in view.message.cget("text"))
    assert not view._reading
    view.refresh()
    wait(lambda: not view._reading and OLD in view.sessions)


def test_removing_a_project_removes_every_entry_of_it(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    entry = "    - project_id: {}\n      working_dir: 'C:\\{}'\n"
    listed = [("a", "one"), ("b", "other"), ("a", "two")]
    config.write_text("agent:\n  projects:\n" + "".join(entry.format(*p) for p in listed), "utf-8")
    remove_project(config, "a")
    assert [p["project_id"] for p in load_agent_section(config)["projects"]] == ["b"]
    remove_project(config, "b")
    assert load_agent_section(config)["projects"] == []


def test_deleted_session_leaves_the_list_but_not_the_claude_file(setup: Setup, work: Path) -> None:
    setup.manager.add_project(str(work))
    path = write_history(setup.root, work)
    setup.allow("shop", work)
    setup.run_agent()
    [found] = setup.manager.sessions()
    setup.manager.continue_session(found)
    [own] = [s for s in setup.manager.sessions() if s.status != EXISTING]
    setup.manager._control("/delete", own.session_id)

    [left] = setup.manager.sessions()
    assert (left.session_id, left.status) == (OLD, EXISTING)
    assert path.exists()
    assert setup.manager.busy_sessions() == 0
