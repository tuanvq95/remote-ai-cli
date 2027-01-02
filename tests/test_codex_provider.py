"""Tests for M07 Codex adapter: JSON-RPC dispatch, status mapping, approvals.

Drives _CodexServer._dispatch with scripted server messages — the exact
shapes captured in spikes/s6-codex-app-server (schema-verified, 0.180.0).
No real codex CLI needed.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

from remote_ai_cli.providers.base import ProviderEvent, ProviderSession, ProviderStatus
from remote_ai_cli.providers.codex_provider import _CodexServer, _SessionEntry


def make_server() -> tuple[_CodexServer, ProviderSession, list[ProviderEvent]]:
    server = _CodexServer("codex.cmd", startup_timeout=5.0)
    handle = ProviderSession(session_id="s1", provider="codex", cwd=".")
    handle.provider_session_id = "thread-1"
    events: list[ProviderEvent] = []
    server.attach("s1", handle)
    server.set_callback("s1", lambda h, e: events.append(e))
    return server, handle, events


def test_thread_status_mapping() -> None:
    server = _CodexServer("codex.cmd", startup_timeout=5.0)
    m = server._map_thread_status
    assert m({"type": "idle"}) == ProviderStatus.IDLE
    assert m({"type": "active"}) == ProviderStatus.RUNNING
    assert m({"type": "active", "activeFlags": ["waitingOnApproval"]}) == (
        ProviderStatus.PENDING_APPROVAL
    )
    assert m({"type": "systemError"}) == ProviderStatus.ERROR
    assert m({"type": "notLoaded"}) == ProviderStatus.IDLE


def test_agent_message_delta_not_emitted_twice() -> None:
    server, handle, events = make_server()
    server._dispatch(
        {
            "method": "item/agentMessage/delta",
            "params": {"threadId": "thread-1", "turnId": "t1", "itemId": "i1", "delta": "hi"},
        }
    )
    # The full text arrives with item/completed; deltas only mark activity.
    assert events == []
    assert handle.status == ProviderStatus.RUNNING


def test_turn_completed_ok_marks_idle() -> None:
    server, handle, events = make_server()
    server._dispatch(
        {
            "method": "turn/completed",
            "params": {
                "threadId": "thread-1",
                "turn": {"id": "t1", "status": "completed"},
            },
        }
    )
    assert handle.status == ProviderStatus.IDLE
    results = [e for e in events if e.is_result]
    assert len(results) == 1
    assert not results[0].is_error


def test_turn_completed_failed_marks_error() -> None:
    server, handle, events = make_server()
    server._dispatch(
        {
            "method": "turn/completed",
            "params": {
                "threadId": "thread-1",
                "turn": {
                    "id": "t1",
                    "status": "failed",
                    "error": {"message": "boom"},
                },
            },
        }
    )
    assert handle.status == ProviderStatus.ERROR
    assert "boom" in handle.last_error
    assert events[-1].is_error


def test_turn_interrupted_text() -> None:
    server, _handle, events = make_server()
    server._dispatch(
        {
            "method": "turn/completed",
            "params": {"threadId": "thread-1", "turn": {"id": "t1", "status": "interrupted"}},
        }
    )
    assert any("interrupted" in e.text for e in events)


def test_other_thread_notification_ignored() -> None:
    server, handle, events = make_server()
    server._dispatch(
        {
            "method": "item/agentMessage/delta",
            "params": {"threadId": "OTHER", "delta": "nope"},
        }
    )
    assert events == []
    assert handle.status == ProviderStatus.CREATING


def test_item_completed_agent_message_and_command() -> None:
    server, _handle, events = make_server()
    server._dispatch(
        {
            "method": "item/completed",
            "params": {
                "threadId": "thread-1",
                "item": {"type": "agentMessage", "text": "final answer"},
            },
        }
    )
    assert any(e.kind == "text" and e.text == "final answer" for e in events)

    server._dispatch(
        {
            "method": "item/completed",
            "params": {
                "threadId": "thread-1",
                "item": {
                    "type": "commandExecution",
                    "command": "ls -la",
                    "status": "completed",
                    "exitCode": 0,
                    "aggregatedOutput": "file.txt",
                },
            },
        }
    )
    log_events = [e for e in events if e.kind == "log"]
    assert log_events and "ls -la" in log_events[-1].text


def test_approval_server_request_flows_to_callback() -> None:
    server, handle, events = make_server()
    server._dispatch(
        {
            "id": 77,
            "method": "item/commandExecution/requestApproval",
            "params": {
                "threadId": "thread-1",
                "turnId": "t1",
                "itemId": "i9",
                "command": "rm -rf /tmp/x",
                "reason": "destructive",
            },
        }
    )
    approvals = [e for e in events if e.kind == "approval_request"]
    assert len(approvals) == 1
    assert approvals[0].approval_id == "77"
    assert approvals[0].approval_kind == "command"
    assert "rm -rf" in approvals[0].text
    assert handle.status == ProviderStatus.PENDING_APPROVAL


def test_a_request_too_long_to_show_is_refused_and_says_so() -> None:
    server, _handle, events = make_server()
    sent = capture(server)
    params = {"threadId": "thread-1", "turnId": "t1", "itemId": "i9", "command": "x" * 5000}
    method = "item/commandExecution/requestApproval"
    server._dispatch({"id": 77, "method": method, "params": params})
    assert sent == [{"id": 77, "result": {"decision": "decline"}}]
    assert [e.kind for e in events] == ["tool"]
    assert "dài hơn 4000 ký tự" in events[0].text


def test_unknown_server_request_gets_empty_result() -> None:
    server, _handle, events = make_server()
    sent: list[dict] = []
    server._send = lambda m: sent.append(m)  # type: ignore[method-assign]
    server._dispatch({"id": 5, "method": "some/unknownRequest", "params": {}})
    assert sent == [{"id": 5, "result": {}}]
    assert events == []


def test_response_correlation_and_initialize_ready() -> None:
    server, _handle, _events = make_server()
    server._send = lambda m: None  # type: ignore[method-assign]
    server._next_id = 10
    from remote_ai_cli.providers.codex_provider import _PendingRequest

    req_id = server._new_id()  # 11
    pending = _PendingRequest(method="initialize")
    with server._pending_lock:
        server._pending[req_id] = pending

    server._dispatch({"id": req_id, "result": {"userAgent": "x"}})
    assert pending.response.is_set()
    assert pending.result == {"userAgent": "x"}


def test_error_response_sets_pending_error() -> None:
    server, _handle, _events = make_server()
    server._send = lambda m: None  # type: ignore[method-assign]
    req_id = server._new_id()
    from remote_ai_cli.providers.codex_provider import _PendingRequest

    pending = _PendingRequest(method="thread/start")
    with server._pending_lock:
        server._pending[req_id] = pending
    server._dispatch({"id": req_id, "error": {"code": -1, "message": "bad params"}})
    assert pending.error == "bad params"


def test_turn_tracking_for_interrupt() -> None:
    server, _handle, _events = make_server()
    assert server.current_turn_id("thread-1") == ""
    server.set_current_turn("thread-1", "turn-9")
    assert server.current_turn_id("thread-1") == "turn-9"
    server.clear_current_turn("thread-1")
    assert server.current_turn_id("thread-1") == ""


def test_session_entry_dataclass() -> None:
    handle = ProviderSession(session_id="x", provider="codex", cwd=".")
    entry = _SessionEntry(handle=handle)
    assert entry.callback is None


def capture(server: _CodexServer) -> list[dict]:
    sent: list[dict] = []
    server._send = lambda m: sent.append(m)  # type: ignore[method-assign]
    return sent


def turn_completed(status: str = "completed") -> dict:
    turn = {"id": "t1", "status": status}
    return {"method": "turn/completed", "params": {"threadId": "thread-1", "turn": turn}}


def test_prompts_run_one_turn_at_a_time() -> None:
    server, _handle, _events = make_server()
    sent = capture(server)
    server.submit_prompt("s1", "a")
    server.submit_prompt("s1", "b")
    assert [m["params"]["input"][0]["text"] for m in sent] == ["a"]
    server._dispatch(turn_completed())
    assert [m["params"]["input"][0]["text"] for m in sent] == ["a", "b"]


def test_rejected_turn_ends_and_next_prompt_runs() -> None:
    server, handle, events = make_server()
    sent = capture(server)
    server.submit_prompt("s1", "a")
    server.submit_prompt("s1", "b")
    server._dispatch({"id": sent[0]["id"], "error": {"message": "bad model"}})
    assert events[-1].is_result and events[-1].is_error and events[-1].text == "bad model"
    assert len(sent) == 2 and handle.status == ProviderStatus.RUNNING


def test_fatal_error_then_failed_turn_reports_once() -> None:
    server, handle, events = make_server()
    capture(server)
    server.submit_prompt("s1", "a")
    params = {"threadId": "thread-1", "error": {"message": "quota"}, "willRetry": False}
    server._dispatch({"method": "error", "params": params})
    assert handle.status == ProviderStatus.RUNNING  # the turn is not over yet
    server._dispatch(turn_completed("failed"))
    assert len([e for e in events if e.is_result]) == 1


def test_server_death_fails_every_session() -> None:
    server, handle, events = make_server()
    server.exit_reason = "gone"
    server._fail_sessions()
    assert handle.status == ProviderStatus.ERROR
    assert handle.last_error == "gone" and events


def test_approval_answers_match_the_protocol() -> None:
    server, handle, events = make_server()
    sent = capture(server)
    asked = {
        "network": {"enabled": True},
        "fileSystem": {"read": ["C:/fixture/in"], "write": ["C:/fixture/out"]},
    }
    for req_id, method in ((1, "commandExecution"), (2, "permissions"), (3, "permissions")):
        scope = {"permissions": asked} if method == "permissions" else {"command": "echo fixture"}
        params = {"threadId": "thread-1", **scope}
        server._dispatch(
            {"id": req_id, "method": f"item/{method}/requestApproval", "params": params}
        )
    permission_events = [e for e in events if e.approval_kind == "permissions"]
    assert len(permission_events) == 2
    assert all("chỉ lượt này" in e.text for e in permission_events)
    assert all(json.dumps(asked, ensure_ascii=False, indent=2) in e.text for e in permission_events)
    server.answer_approval(handle, "1", True)
    server.answer_approval(handle, "2", True)
    server.answer_approval(handle, "3", False)
    assert [m["result"] for m in sent] == [
        {"decision": "accept"},
        {"permissions": asked, "scope": "turn"},
        {"permissions": {}, "scope": "turn"},
    ]
    assert sent[0]["id"] == 1  # original type
    with pytest.raises(RuntimeError):
        server.answer_approval(handle, "1", True)


def test_file_change_approval_uses_matching_turn_and_item_without_diff() -> None:
    server, handle, events = make_server()
    sent = capture(server)
    other = ProviderSession(session_id="s2", provider="codex", cwd=".")
    other.provider_session_id = "thread-2"
    server.attach("s2", other)
    params = {"threadId": "thread-1", "turnId": "t1", "itemId": "patch1"}
    item = {
        "type": "fileChange",
        "id": "patch1",
        "changes": [
            {"kind": {"type": "add"}, "path": "C:/fixture/new.txt", "diff": "hidden contents"},
            {"kind": {"type": "delete"}, "path": "C:/fixture/old.txt", "diff": "hidden contents"},
            {
                "kind": {"type": "update", "move_path": "C:/fixture/moved.txt"},
                "path": "C:/fixture/source.txt",
                "diff": "hidden contents",
            },
        ],
    }
    item_params = {"threadId": "thread-1", "turnId": "t1", "item": item}
    server._dispatch({"method": "item/started", "params": item_params})
    method = "item/fileChange/requestApproval"
    server._dispatch({"id": 41, "method": method, "params": {**params, "turnId": "other"}})
    server._dispatch({"id": 40, "method": method, "params": {**params, "threadId": "thread-2"}})
    server._dispatch({"id": 42, "method": method, "params": {**params, "grantRoot": "C:/fixture"}})
    [approval] = [e for e in events if e.kind == "approval_request"]
    assert approval.approval_id == "42"
    assert 'Thêm: "C:/fixture/new.txt"' in approval.text
    assert 'Xóa: "C:/fixture/old.txt"' in approval.text
    assert 'Sửa: "C:/fixture/source.txt" → "C:/fixture/moved.txt"' in approval.text
    assert 'Gốc xin quyền ghi cho phiên này: "C:/fixture"' in approval.text
    assert "hidden contents" not in approval.text
    server.answer_approval(handle, "42", True)
    server._dispatch({"method": "item/completed", "params": item_params})
    server._dispatch({"id": 43, "method": method, "params": params})
    assert sent == [
        {"id": 41, "result": {"decision": "decline"}},
        {"id": 40, "result": {"decision": "decline"}},
        {"id": 42, "result": {"decision": "accept"}},
        {"id": 43, "result": {"decision": "decline"}},
    ]


def test_network_approval_shows_effective_destination() -> None:
    server, handle, events = make_server()
    sent = capture(server)
    params = {
        "threadId": "thread-1",
        "turnId": "t1",
        "itemId": "i1",
        "command": "echo fixture",
        "networkApprovalContext": {"host": "example.test:8443", "protocol": "https"},
    }
    server._dispatch(
        {"id": 51, "method": "item/commandExecution/requestApproval", "params": params}
    )
    [approval] = [e for e in events if e.kind == "approval_request"]
    assert "Đích mạng" in approval.text
    assert "example.test:8443" in approval.text and "https" in approval.text
    server.answer_approval(handle, "51", False)
    assert sent == [{"id": 51, "result": {"decision": "decline"}}]


@pytest.mark.parametrize(
    "kind,scope,result",
    [
        ("commandExecution", {"reason": "missing command"}, {"decision": "decline"}),
        ("commandExecution", {"command": "x" * 4000}, {"decision": "decline"}),
        (
            "commandExecution",
            {"command": "echo fixture", "networkApprovalContext": {"protocol": "https"}},
            {"decision": "decline"},
        ),
        ("permissions", {"permissions": {}}, {"permissions": {}, "scope": "turn"}),
        (
            "permissions",
            {"permissions": {"other": True}},
            {"permissions": {}, "scope": "turn"},
        ),
    ],
)
def test_approval_with_undisplayable_scope_is_denied(kind: str, scope: dict, result: dict) -> None:
    server, handle, events = make_server()
    sent = capture(server)
    params = {"threadId": "thread-1", **scope}
    server._dispatch({"id": 61, "method": f"item/{kind}/requestApproval", "params": params})
    assert not any(e.kind == "approval_request" for e in events)
    assert sent == [{"id": 61, "result": result}]
    with pytest.raises(RuntimeError):
        server.answer_approval(handle, "61", True)


def test_resolved_approval_is_retired_only_for_the_original_session() -> None:
    server, handle, events = make_server()
    sent = capture(server)
    replacement = ProviderSession(session_id="s1", provider="codex", cwd=".")
    replacement.provider_session_id = "thread-1"
    method = "item/commandExecution/requestApproval"
    params = {"threadId": "thread-1", "turnId": "t1", "command": "echo fixture"}
    server._dispatch({"id": 71, "method": method, "params": params})
    server._dispatch({"id": 72, "method": method, "params": params})
    with pytest.raises(RuntimeError):
        server.answer_approval(replacement, "72", True)

    resolved = {
        "method": "serverRequest/resolved",
        "params": {"threadId": "thread-1", "requestId": 71},
    }
    server._dispatch(resolved)
    assert [e.approval_id for e in events if e.kind == "approval_cancelled"] == ["71"]
    assert handle.status == ProviderStatus.PENDING_APPROVAL
    with pytest.raises(RuntimeError):
        server.answer_approval(handle, "71", True)

    server.answer_approval(handle, "72", False)
    server._dispatch({**resolved, "params": {"threadId": "thread-1", "requestId": 72}})
    assert [e.approval_id for e in events if e.kind == "approval_cancelled"] == ["71"]
    assert not server.has_pending_approval(handle)
    assert sent == [{"id": 72, "result": {"decision": "decline"}}]


def test_completed_turn_no_longer_accepts_a_provider_decision() -> None:
    server, handle, _events = make_server()
    sent = capture(server)
    server._dispatch(
        {
            "id": 81,
            "method": "item/commandExecution/requestApproval",
            "params": {"threadId": "thread-1", "turnId": "t1", "command": "echo fixture"},
        }
    )
    server._dispatch(
        {
            "method": "turn/completed",
            "params": {"threadId": "thread-1", "turn": {"id": "t1", "status": "interrupted"}},
        }
    )
    with pytest.raises(RuntimeError):
        server.answer_approval(handle, "81", True)
    assert sent == []


@pytest.mark.skipif(os.name != "nt", reason="npm shims are .cmd files on Windows")
def test_silent_server_times_out_instead_of_hanging(tmp_path: Path) -> None:
    shim = tmp_path / "codex.cmd"
    shim.write_text(f'@"{sys.executable}" -c "import time; time.sleep(30)"\n')
    server = _CodexServer(str(shim), startup_timeout=1.0)
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="handshake"):
        server.start()
    assert time.monotonic() - started < 15
    assert not server.alive()


def test_actions_are_reported_one_line_each() -> None:
    server, _handle, events = make_server()
    for item in (
        {"type": "commandExecution", "command": "npm test", "status": "failed", "exitCode": 1},
        {"type": "fileChange", "changes": [{"path": "a.py"}], "status": "completed"},
    ):
        params = {"threadId": "thread-1", "item": item}
        server._dispatch({"method": "item/completed", "params": params})
    lines = [e.text for e in events if e.kind == "tool"]
    assert lines == ["▸ Lệnh: npm test (exit 1)", "▸ Sửa file: a.py"]


def test_model_and_compact_commands() -> None:
    server, handle, events = make_server()
    sent: list[tuple[str, dict]] = []
    server.request_async = lambda m, p, on_error=None: sent.append((m, p))  # type: ignore
    server.submit_prompt("s1", "/model gpt-x")
    assert sent == [] and events[-1].is_result and handle.extra["model_override"] == "gpt-x"
    server.submit_prompt("s1", "hello")
    assert sent[-1][0] == "turn/start" and sent[-1][1]["model"] == "gpt-x"
    server._dispatch(
        {"method": "turn/completed", "params": {"threadId": "thread-1", "turn": {"id": "t"}}}
    )
    server.submit_prompt("s1", "/compact")
    assert sent[-1] == ("thread/compact/start", {"threadId": "thread-1"})
