"""Contract tests for the client: the `view` and `submit` actions."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from contract_env import NODE, REPLY, Bridge, Env
from remote_ai_cli.claude_limits import Limit
from remote_ai_cli.providers.base import ProviderEvent, ProviderStatus

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


def chat(env: Env, *prompts: str) -> str:
    """A session opened from the sheet, with `prompts` sent to the agent."""
    env.type("/new proj-a claude api", *prompts)
    env.tick()
    return env.open_session()


def texts(view: dict[str, Any]) -> list[str]:
    return [o["content"] for o in view["outputs"]]


# --- view -----------------------------------------------------------------------


def test_view_returns_only_changes(env: Env) -> None:
    sid = chat(env, "xin chao")
    first = env.client_view(sid)
    assert [c["text"] for c in first["commands"]] == ["/new proj-a claude api", "xin chao"]
    assert [s["title"] for s in first["sessions"]] == ["api"]
    assert first["samples"] == [{"name": "/review", "description": "Review code"}]
    again = env.client_view(sid, since=first["rev"])
    assert again["unchanged"] is True and again["rev"] == first["rev"]
    assert "sessions" not in again and again["server_time"]


def test_view_after_reply_has_only_the_new_output(env: Env) -> None:
    sid = chat(env, "viec 1")
    env.claude.finish(sid, "cu")
    env.type("viec 2")
    env.tick()
    before = env.client_view(sid)
    env.claude.finish(sid, "xong")
    env.tick()
    view = env.client_view(sid, since=before["rev"])
    assert texts(view) == ["xong"]
    [command] = view["commands"]
    assert (command["text"], command["status"]) == ("viec 2", "DONE")
    assert view["outputs"][0]["command_id"] == command["command_id"]
    assert view["active"] == []


def test_view_reads_rows_written_before_rev_existed(env: Env) -> None:
    sid = chat(env, "viec")
    env.claude.finish(sid, "xong")
    env.tick()
    env.bridge.call("forgetRev")
    view = env.client_view(sid)
    assert len(view["commands"]) == 2
    assert texts(view)[1:] == ["xong"]  # the first one answers /new
    assert env.client_view(sid, since=view["rev"])["unchanged"] is True
    env.type("moi")
    assert [c["text"] for c in env.client_view(sid, since=view["rev"])["commands"]] == ["moi"]


def test_view_unchanged_does_not_open_the_spreadsheet(env: Env) -> None:
    rev = env.client_view(chat(env))["rev"]
    opened = env.bridge.call("opened")
    env.client_view(since=rev)
    assert env.bridge.call("opened") == opened


def test_outputs_tell_which_command_was_typed_before_them(env: Env) -> None:
    sid = chat(env, "viec")
    request = ask_approval(env, sid, "r1")
    before = env.client_view(sid)
    env.client_submit("app-00000001", "/ok", session_id=sid, approval_id=request)
    env.tick()
    env.claude.finish(sid, "xong")
    env.tick()

    [prompt] = [c["command_id"] for c in before["commands"] if c["text"] == "viec"]
    assert before["outputs"][-1]["after"] == prompt
    news = env.client_view(sid, since=before["rev"])["outputs"]
    [result] = [o for o in news if o["content"] == "xong"]
    assert (result["command_id"], result["after"]) == (prompt, "app-00000001")


def test_view_keeps_other_sessions_out(env: Env) -> None:
    first = chat(env, "cua a")
    second = chat(env, "cua b")
    env.claude.emit(second, ProviderEvent(kind="tool", text="cua b"))
    env.tick()
    view = env.client_view(first)
    assert "cua b" not in texts(view)
    assert "cua b" in texts(env.client_view(second))
    assert {a["session_id"] for a in view["active"]} == {first, second}
    assert [s["session_id"] for s in view["sessions"]] == [first, second]


def test_heartbeat_moves_last_contact_without_new_rev(env: Env) -> None:
    before = env.client_view(chat(env))
    assert before["last_contact"] == ""
    env.core.heartbeat()
    after = env.client_view(since=before["rev"])
    assert after["unchanged"] is True and after["last_contact"]


def test_limits_reach_the_client_with_the_heartbeat(env: Env) -> None:
    before = env.client_view(chat(env))
    assert before["limits"] is None  # an agent that never read them
    env.core.ask_limits = lambda: [
        Limit("5 giờ", 42.0, datetime(2027, 1, 2, 20, 10, tzinfo=UTC)),
        Limit("Tuần", 0.0, None),
    ]
    env.core.read_limits()
    assert env.core._limits_thread is not None
    env.core._limits_thread.join(5)
    env.client.offline = True
    env.core.heartbeat()
    env.client.offline = False
    env.core.heartbeat()  # a lost heartbeat does not lose the reading

    after = env.client_view(since=before["rev"])
    assert after["unchanged"] is True and after["limits"]["read_at"]
    assert after["limits"]["windows"] == [
        {"label": "5 giờ", "percent": 42, "resets_at": "2027-01-02T20:10:00+00:00"},
        {"label": "Tuần", "percent": 0, "resets_at": ""},
    ]
    env.core.heartbeat()  # without a new reading the last one stays
    assert env.client_view()["limits"] == after["limits"]


def test_view_lists_requests_waiting_in_every_session(env: Env) -> None:
    sid = chat(env, "xoa file")
    env.claude.handles[sid].status = ProviderStatus.PENDING_APPROVAL
    request = ProviderEvent(kind="approval_request", text="Bash: rm a.txt", approval_id="7")
    env.claude.emit(sid, request)
    env.tick()
    view = env.client_view("")
    [approval] = view["approvals"]
    assert approval["approval_id"] and approval["session_id"] == sid
    assert "rm a.txt" in approval["detail"]
    env.type(f"/ok {approval['approval_id']}")
    env.tick()
    assert env.client_view("", since=view["rev"])["approvals"] == []


def test_view_notices_a_removed_row(env: Env) -> None:
    sid = chat(env)
    before = env.client_view(sid)
    assert [p["project_id"] for p in before["projects"]] == []
    env.core.mirror_projects()
    env.tick()
    added = env.client_view(sid, since=before["rev"])
    assert [p["project_id"] for p in added["projects"]] == ["proj-a"]
    env.db.execute("UPDATE projects SET allowed = 0")
    env.core.mirror_projects()
    env.tick()
    assert env.client_view(sid, since=added["rev"])["projects"] == []


# A client stops asking once nothing is pending: the answer must be there by then.


def test_command_is_not_done_before_its_answer(env: Env) -> None:
    sid = chat(env)
    env.client_submit("app-00000001", "/status", session_id=sid)
    env.core.poll_once()
    view = env.client_view(sid)
    assert view["active"] == []
    assert len(texts(view)) == 2  # the answers to /new and /status


def test_turn_ending_during_a_send_is_not_done_before_its_answer(env: Env) -> None:
    sid = chat(env, "viec")
    env.claude.emit(sid, ProviderEvent(kind="tool", text="▸ Read a.py"))
    send = env.transport.append_output

    def slow_send(rows: list[list[Any]]) -> None:
        send(rows)
        env.transport.append_output = send  # type: ignore[method-assign]
        env.claude.finish(sid, "xong")

    env.transport.append_output = slow_send  # type: ignore[method-assign]
    env.core.flush_output_once()
    env.core._flush_transport()
    view = env.client_view(sid)
    assert view["active"] == [] and texts(view)[-1] == "xong"


def test_long_backlog_is_sent_before_done(env: Env) -> None:
    sid = chat(env, "viec")
    for i in range(120):
        env.claude.emit(sid, ProviderEvent(kind="tool", text=f"▸ {i}"))
    env.claude.finish(sid, "xong")
    env.core._flush_transport()
    view = env.client_view(sid)
    assert view["active"] == [] and texts(view)[-1] == "xong"


def test_done_waits_when_the_answer_cannot_be_sent(env: Env) -> None:
    sid = chat(env, "viec")
    env.claude.finish(sid, "xong")
    env.client.offline = True
    env.core._flush_transport()
    env.client.offline = False
    assert len(env.client_view(sid)["active"]) == 1
    env.core._flush_transport()
    view = env.client_view(sid)
    assert view["active"] == [] and texts(view)[-1] == "xong"


def test_history_survives_a_sheet_without_spare_columns(env: Env) -> None:
    sid = chat(env, "viec")
    env.bridge.call("narrow", columns=24)  # the user deleted the unused columns
    env.type("them")
    view = env.client_view(sid)
    assert [c["text"] for c in view["commands"]] == ["/new proj-a claude api", "viec", "them"]


@pytest.mark.parametrize("since", ["abc", None, -1, 10**9])
def test_unusable_since_returns_everything(env: Env, since: Any) -> None:
    sid = chat(env, "viec")
    assert len(env.client_view(sid, since=since)["commands"]) == 2


# --- submit ---------------------------------------------------------------------

NEW = {"project_id": "proj-a", "provider": "claude", "title": ""}


def prompts(env: Env) -> list[tuple[str, ...]]:
    return [c for c in env.claude.calls if c[0] == "prompt"]


def ask_approval(env: Env, sid: str, native_id: str) -> str:
    """The AI asks for permission in `sid`; returns the id shown to the client."""
    env.claude.handles[sid].status = ProviderStatus.PENDING_APPROVAL
    request = ProviderEvent(kind="approval_request", text="Bash: rm a", approval_id=native_id)
    env.claude.emit(sid, request)
    env.tick()
    waiting = env.client_view(sid)["approvals"]
    return str(next(a["approval_id"] for a in waiting if a["session_id"] == sid))


def test_submit_same_id_runs_once(env: Env) -> None:
    sid = chat(env)
    sent = env.client_submit("app-00000001", "xin chao", session_id=sid)
    assert sent["success"] is True
    assert (sent["status"], sent["session_id"], sent["duplicate"]) == ("PENDING", sid, False)
    data = env.data()
    again = env.client_submit("app-00000001", "xin chao", session_id=sid)
    assert again["duplicate"] is True and again["status"] == "PENDING"
    assert env.data() == data
    env.tick()
    assert env.client_submit("app-00000001", "xin chao", session_id=sid)["status"] == "RUNNING"
    env.tick()
    assert prompts(env) == [("prompt", sid, "xin chao")]


@pytest.mark.parametrize("command_id", ["", "short", "x" * 65, "co dau cach", "=1+1+1+1", None])
def test_submit_refuses_a_bad_id(env: Env, command_id: Any) -> None:
    sid = chat(env)
    data = env.data()
    reply = env.client_submit(command_id, "xin chao", session_id=sid)
    assert reply == {"success": False, "error": "command_id không hợp lệ"}
    assert env.data() == data


def test_submit_too_long_is_refused(env: Env) -> None:
    sid = chat(env)
    data = env.data()
    reply = env.client_submit("app-00000001", "x" * 45_001, session_id=sid)
    assert reply == {"success": False, "error": "Tin quá dài (tối đa 45.000 ký tự)"}
    assert env.data() == data
    env.client_submit("app-00000002", "x" * 45_000, session_id=sid)
    env.tick()
    assert prompts(env) == [("prompt", sid, "x" * 45_000)]


def test_sample_that_grows_too_long_is_not_cut(env: Env) -> None:
    sid = chat(env)
    env.bridge.call("cell", row=7, column=15, value="Review thật kỹ giúp tôi: {noidung}")
    reply = env.client_submit("app-00000001", "/review " + "x" * 44_990, session_id=sid)
    assert reply["status"] == "FAILED" and "Tin quá dài" in reply["error"]
    env.tick()
    assert prompts(env) == []


@pytest.mark.parametrize("body", [{}, {"session_id": ""}, {"session_id": "s-gone"}])
def test_submit_needs_an_existing_session(env: Env, body: dict[str, str]) -> None:
    chat(env)
    data = env.data()
    reply = env.client_submit("app-00000001", "xin chao", **body)
    assert reply == {"success": False, "error": "Không tìm thấy cuộc chat"}
    assert env.data() == data


def test_submit_refuses_an_empty_line(env: Env) -> None:
    reply = env.client_submit("app-00000001", "  \n ", session_id=chat(env))
    assert reply == {"success": False, "error": "Tin trống"}


def test_submit_new_session_then_prompt(env: Env) -> None:
    text = "Sửa giúp tôi\n  trang đăng nhập " + "🙂" * 60
    sent = env.client_submit("app-00000001", text, new_session=NEW)
    sid = sent["session_id"]
    assert sent["status"] == "PENDING" and sid
    again = env.client_submit("app-00000001", text, new_session=NEW)
    assert again["duplicate"] is True and again["session_id"] == sid
    env.tick()
    assert [c[:2] for c in env.claude.calls] == [("start", sid), ("prompt", sid)]
    assert env.claude.calls[1][2] == text
    [session] = env.client_view(sid)["sessions"]
    assert session["title"] == ("Sửa giúp tôi trang đăng nhập " + "🙂" * 60)[:60]
    assert session["session_id"] == sid and session["status"] == "RUNNING"


def test_new_session_title_may_have_spaces(env: Env) -> None:
    new = {**NEW, "title": "  Sửa   lỗi login "}
    sid = env.client_submit("app-00000001", "viec", new_session=new)["session_id"]
    env.tick()
    row = env.db.one("SELECT title FROM sessions WHERE session_id = ?", (sid,))
    assert row is not None and row["title"] == "Sửa lỗi login"


@pytest.mark.parametrize(
    "new", [{**NEW, "provider": "gemini"}, {**NEW, "project_id": ""}, {**NEW, "project_id": "a b"}]
)
def test_new_session_refuses_bad_choices(env: Env, new: dict[str, str]) -> None:
    data = env.data()
    reply = env.client_submit("app-00000001", "viec", new_session=new)
    assert reply == {"success": False, "error": "Dự án hoặc loại AI không hợp lệ"}
    assert env.data() == data


def test_failed_new_keeps_error_in_its_session(env: Env) -> None:
    before = chat(env)
    new = {**NEW, "project_id": "nope"}
    sid = env.client_submit("app-00000001", "viec", new_session=new)["session_id"]
    env.tick()
    view = env.client_view(sid)
    assert {s["session_id"]: s["status"] for s in view["sessions"]}[sid] == "ERROR"
    assert [c["status"] for c in view["commands"]] == ["FAILED", "FAILED"]
    assert "nope" in view["commands"][0]["reply"]
    assert view["active"] == [] and prompts(env) == []
    assert env.open_session() == before


def test_submit_does_not_move_the_sheet_selection(env: Env) -> None:
    opened = chat(env)
    shown = env.view()["session"]
    sid = env.client_submit("app-00000001", "viec", new_session=NEW)["session_id"]
    env.client_submit("app-00000002", "/new proj-a claude khac", session_id=sid)
    env.client_submit("app-00000003", "/open 1", session_id=sid)
    env.tick()
    assert sid != opened and env.open_session() == opened
    assert env.view()["session"] == shown


def test_open_from_client_points_at_the_list(env: Env) -> None:
    reply = env.client_submit("app-00000001", "/open 1", session_id=chat(env))
    assert reply["success"] is True and reply["status"] == "FAILED"
    assert reply["error"] == "Chọn cuộc chat trong danh sách bên trái"


def test_approve_needs_the_matching_request(env: Env) -> None:
    first, second = chat(env, "viec a"), chat(env, "viec b")
    request = ask_approval(env, second, "r2")
    bad = [(first, request), (second, "apr-khac"), (second, ""), (second, None)]
    for n, (sid, approval_id) in enumerate(bad):
        reply = env.client_submit(f"app-0000000{n}", "/ok", session_id=sid, approval_id=approval_id)
        assert (reply["status"], reply["error"]) == ("FAILED", "Yêu cầu đã hết hiệu lực")
    env.client_submit("app-00000010", "/no", session_id=second, approval_id=request)
    env.tick()
    assert [c for c in env.claude.calls if c[0] == "approval"] == [("approval", "r2", "False")]
    late = env.client_submit("app-00000011", "/ok", session_id=second, approval_id=request)
    assert late["status"] == "FAILED"


def test_approve_from_client(env: Env) -> None:
    sid = chat(env, "viec")
    request = ask_approval(env, sid, "r1")
    env.client_submit("app-00000001", "/ok", session_id=sid, approval_id=request)
    env.tick()
    assert ("approval", "r1", "True") in env.claude.calls
    assert env.client_view(sid)["approvals"] == []


def test_request_answered_from_both_sides_counts_once(env: Env) -> None:
    sid = chat(env, "viec")
    request = ask_approval(env, sid, "r1")
    env.client_submit("app-00000001", "/no", session_id=sid, approval_id=request)
    env.type(f"/ok {request}")  # the sheet still shows the request until the agent answers
    env.tick()
    assert [c for c in env.claude.calls if c[0] == "approval"] == [("approval", "r1", "False")]
    late = env.client_view(sid)["commands"][-1]
    assert (late["text"], late["status"]) == (f"/ok {request}", "FAILED")
    assert late["reply"] == "Yêu cầu đã được trả lời hoặc đã hết hiệu lực"
    assert env.view()["hint"] == ""


def test_sample_command_expands(env: Env) -> None:
    sid = chat(env)
    env.client_submit("app-00000001", "/review a.py", session_id=sid)
    env.tick()
    assert prompts(env) == [("prompt", sid, "Review a.py")]
    assert env.client_view(sid)["commands"][-1]["text"] == "/review a.py"


def test_formula_in_a_message_stays_text(env: Env) -> None:
    sid = chat(env)
    env.client_submit("app-00000001", "=1+1", session_id=sid)
    env.tick()
    assert prompts(env) == [("prompt", sid, "=1+1")]


def test_ok_with_more_text_approves_nothing(env: Env) -> None:
    sid = chat(env, "viec")
    request = ask_approval(env, sid, "r1")
    reply = env.client_submit(
        "app-00000001", "/ok nhưng đừng xóa", session_id=sid, approval_id=request
    )
    env.tick()
    assert reply["status"] == "FAILED"
    assert [c for c in env.claude.calls if c[0] == "approval"] == []


@pytest.mark.parametrize("beside", [True, False])
def test_client_may_type_the_id(env: Env, beside: bool) -> None:
    sid = chat(env, "viec")
    request = ask_approval(env, sid, "r1")
    extra = {"approval_id": request} if beside else {}
    env.client_submit("app-00000001", f"/ok {request}", session_id=sid, **extra)
    env.tick()
    assert ("approval", "r1", "True") in env.claude.calls


def test_client_naming_two_requests_approves_none(env: Env) -> None:
    sid = chat(env, "viec")
    first, second = ask_approval(env, sid, "r1"), "khac12"
    reply = env.client_submit("app-00000001", f"/ok {second}", session_id=sid, approval_id=first)
    env.tick()
    assert reply["status"] == "FAILED"
    assert [c for c in env.claude.calls if c[0] == "approval"] == []


def kept_text(env: Env) -> str:
    """Everything the AI server still holds about its sessions."""
    tables = ("sessions", "commands", "events", "approvals")
    return str([tuple(r) for t in tables for r in env.db.query(f"SELECT * FROM {t}")])


def test_delete_removes_the_chat_everywhere(env: Env) -> None:
    kept, gone = chat(env, "viec giu"), chat(env, "viec bi mat")
    ask_approval(env, gone, "r1")
    env.type("/open 2")
    assert env.open_session() == gone
    rev = env.client_view()["rev"]
    env.client_submit("app-00000001", "/delete", session_id=gone)
    env.tick()

    assert ("close", gone) in env.claude.calls
    view = env.client_view(gone, since=rev)
    assert [s["session_id"] for s in view["sessions"]] == [kept]
    assert gone not in str(view["active"]) and view["approvals"] == [] and view["commands"] == []
    assert gone not in str(env.data()) and "viec bi mat" not in str(env.data())
    assert env.open_session() == ""
    assert "viec bi mat" not in kept_text(env) and "viec giu" in kept_text(env)
    reply = env.client_submit("app-00000002", "/resume", session_id=gone)
    assert reply == {"success": False, "error": "Không tìm thấy cuộc chat"}


def test_a_deleted_chat_stays_away(env: Env) -> None:
    sid = chat(env)
    handle = env.claude.handles[sid]
    env.client_submit("app-00000001", "/delete", session_id=sid)
    env.tick()
    env.claude.callbacks[sid](handle, ProviderEvent(kind="text", text="tre"))  # a late answer
    env.core._mirrored.clear()  # what a restart forgets
    env.core._reconcile_boot()
    env.manager.reconcile_boot()
    env.tick()
    assert env.client_view()["sessions"] == [] and sid not in str(env.data())


def test_delete_reaches_the_sheet_after_a_lost_connection(env: Env) -> None:
    sid = chat(env)
    env.client_submit("app-00000001", "/delete", session_id=sid)
    commands = env.transport.fetch_commands()
    env.transport.fetch_commands = lambda: commands  # type: ignore[method-assign]
    env.client.offline = True
    env.tick()
    assert [s["session_id"] for s in env.client_view()["sessions"]] == [sid]
    env.client.offline = False
    env.tick()
    assert env.client_view()["sessions"] == []


def test_a_chat_that_could_not_be_created_can_be_deleted(env: Env) -> None:
    new = {**NEW, "project_id": "nope"}
    sid = env.client_submit("app-00000001", "viec", new_session=new)["session_id"]
    env.tick()
    env.client_submit("app-00000002", "/delete", session_id=sid)
    env.tick()
    assert env.client_view()["sessions"] == []


def test_delete_typed_on_the_sheet(env: Env) -> None:
    env.type("/new proj-a claude mot", "/new proj-a claude hai")
    env.tick()
    env.type("/delete")
    env.tick()
    assert [s[1] for s in env.view()["sessions"]] == ["mot"]
    assert env.open_session() == ""


def test_delete_with_more_text_deletes_nothing(env: Env) -> None:
    sid = chat(env)
    reply = env.client_submit("app-00000001", "/delete file a.txt", session_id=sid)
    assert reply["status"] == "FAILED"
    env.tick()
    assert [s["session_id"] for s in env.client_view()["sessions"]] == [sid]


def test_delete_waits_for_approval_like_end(tmp_path: Path, bridge: Bridge) -> None:
    env = Env(tmp_path, bridge, approve_actions=["CLOSE_SESSION"])
    env.type("/new proj-a claude", "/delete")
    env.tick()
    assert "chờ duyệt" in env.row("/delete")[REPLY] and len(env.view()["sessions"]) == 1
    [approval] = env.client_view("")["approvals"]
    env.type(f"/ok {approval['approval_id']}")
    env.tick()
    env.tick()
    assert env.view()["sessions"] == []
