"""Tests for M07 Codex adapter: JSON-RPC dispatch, status mapping, approvals.

Drives _CodexServer._dispatch with scripted server messages — the exact
shapes captured in spikes/s6-codex-app-server (schema-verified, 0.180.0).
No real codex CLI needed.
"""

from __future__ import annotations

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
