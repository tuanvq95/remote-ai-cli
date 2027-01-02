"""Tests for the Claude adapter's stream-json parsing (no real CLI needed).

Drives _ClaudeSessionProc._handle_event with scripted events — the exact
event shapes captured in spikes/s3-claude-headless (init, assistant, result).
"""

from __future__ import annotations

import subprocess
import sys
import threading

import pytest

from remote_ai_cli.providers.base import ProviderEvent, ProviderSession, ProviderStatus
from remote_ai_cli.providers.claude_provider import (
    ClaudeProvider,
    _ClaudeSessionProc,
    _describe_request,
)
from remote_ai_cli.providers.process import stop_process


def make_proc() -> tuple[_ClaudeSessionProc, list[ProviderEvent]]:
    proc = _ClaudeSessionProc("claude.exe", ".", ["claude.exe"])
    handle = ProviderSession(session_id="s1", provider="claude", cwd=".")
    proc.handle = handle
    events: list[ProviderEvent] = []
    proc.set_callback(lambda h, e: events.append(e))
    return proc, events


def make_asking_proc(
    tool: str = "Bash", tool_input: dict | None = None
) -> tuple[_ClaudeSessionProc, list[ProviderEvent], list[dict]]:
    proc, events = make_proc()
    sent: list[dict] = []
    proc.enqueue = lambda msg: sent.append(msg)  # type: ignore[method-assign]
    ask(proc, "r1", tool, tool_input or {"command": "npm test"})
    return proc, events, sent


def ask(proc: _ClaudeSessionProc, request_id: str, tool: str, tool_input: dict) -> None:
    request = {"subtype": "can_use_tool", "tool_name": tool, "input": tool_input}
    proc._handle_event({"type": "control_request", "request_id": request_id, "request": request})


def test_permission_request_is_surfaced_and_waits() -> None:
    proc, events, sent = make_asking_proc()
    assert sent == []
    assert proc.handle is not None
    assert proc.handle.status == ProviderStatus.PENDING_APPROVAL
    assert events[-1].kind == "approval_request"
    assert events[-1].approval_id == "r1"
    assert events[-1].text == "Bash: npm test"
    # Text arriving meanwhile must not hide that we are waiting.
    text = {"content": [{"type": "text", "text": "hm"}]}
    proc._handle_event({"type": "assistant", "message": text})
    assert proc.handle.status == ProviderStatus.PENDING_APPROVAL


@pytest.mark.parametrize("approve", [True, False])
def test_permission_answer_shape(approve: bool) -> None:
    proc, _events, sent = make_asking_proc()
    proc.answer_request("r1", approve)
    response = sent[0]["response"]
    assert response["request_id"] == "r1" and response["subtype"] == "success"
    if approve:
        assert response["response"] == {
            "behavior": "allow",
            "updatedInput": {"command": "npm test"},
        }
    else:
        assert response["response"]["behavior"] == "deny"
    assert proc.handle is not None
    assert proc.handle.status == ProviderStatus.RUNNING
    with pytest.raises(RuntimeError):
        proc.answer_request("r1", approve)  # answered once only


def test_two_requests_keep_waiting_until_both_answered() -> None:
    proc, _events, _sent = make_asking_proc()
    ask(proc, "r2", "Write", {"file_path": "a.txt", "content": "x"})
    proc.answer_request("r1", True)
    assert proc.handle is not None
    assert proc.handle.status == ProviderStatus.PENDING_APPROVAL
    proc.answer_request("r2", True)
    assert proc.handle.status == ProviderStatus.RUNNING


def test_stop_denies_and_cancels_pending_requests() -> None:
    proc, events, sent = make_asking_proc()
    proc.deny_all_requests("stopped")
    assert sent[0]["response"]["response"] == {"behavior": "deny", "message": "stopped"}
    assert events[-1].kind == "approval_cancelled" and events[-1].approval_id == "r1"
    assert not proc.has_requests()


def test_cli_can_cancel_a_request() -> None:
    proc, events, sent = make_asking_proc()
    proc._handle_event({"type": "control_cancel_request", "request_id": "r1"})
    assert sent == [] and not proc.has_requests()
    assert events[-1].kind == "approval_cancelled"


def test_user_question_and_unknown_requests_are_not_left_hanging() -> None:
    proc, _events, sent = make_asking_proc("AskUserQuestion", {"questions": []})
    assert sent[0]["response"]["response"]["behavior"] == "deny"
    other = {"type": "control_request", "request_id": "r9", "request": {"subtype": "x"}}
    proc._handle_event(other)
    assert sent[1]["response"]["subtype"] == "error"
    assert not proc.has_requests()


def test_long_request_says_it_was_cut() -> None:
    _proc, events, _sent = make_asking_proc(tool_input={"command": "a" * 5000})
    assert len(events[-1].text) < 3100 and "đã cắt" in events[-1].text


def test_init_event_sets_idle_and_captures_session_id() -> None:
    proc, events = make_proc()
    proc._handle_event({"type": "system", "subtype": "init", "session_id": "psid-42"})
    assert proc.init_seen.is_set()
    assert proc.handle is not None
    assert proc.handle.status == ProviderStatus.IDLE
    assert proc.handle.provider_session_id == "psid-42"
    assert events[0].kind == "system"


def test_assistant_text_emitted() -> None:
    proc, events = make_proc()
    proc._handle_event(
        {
            "type": "assistant",
            "message": {"content": [{"type": "text", "text": "hello"}]},
        }
    )
    assert any(e.kind == "text" and e.text == "hello" for e in events)
    assert proc.handle is not None
    assert proc.handle.status == ProviderStatus.RUNNING


def test_result_ok_marks_idle() -> None:
    proc, events = make_proc()
    proc._handle_event(
        {"type": "result", "is_error": False, "result": "done", "session_id": "psid-9"}
    )
    assert proc.handle is not None
    assert proc.handle.status == ProviderStatus.IDLE
    result_events = [e for e in events if e.is_result]
    assert len(result_events) == 1
    assert not result_events[0].is_error
    assert result_events[0].provider_session_id == "psid-9"


def test_result_error_marks_error_status() -> None:
    proc, events = make_proc()
    proc._handle_event(
        {
            "type": "result",
            "is_error": True,
            "result": "aborted",
            "terminal_reason": "aborted_streaming",
        }
    )
    assert proc.handle is not None
    assert proc.handle.status == ProviderStatus.ERROR
    assert "aborted" in proc.handle.last_error
    assert events[-1].is_error


def test_non_json_and_unknown_events_ignored() -> None:
    proc, _events = make_proc()
    proc._handle_event({"type": "stream_event", "data": {"x": 1}})
    assert _events == []
    assert proc.handle is not None
    assert proc.handle.status == ProviderStatus.CREATING


def test_prompt_serialization_queues_extra_prompts() -> None:
    """Two prompts before the first result: second waits, then flows on result."""
    proc, _events = make_proc()
    sent: list[dict] = []
    proc.enqueue = lambda msg: sent.append(msg)  # type: ignore[method-assign]

    proc._pending_prompts.append("p1")
    proc.turn_active = True
    proc._send_next_prompt()
    assert sent and sent[0]["type"] == "user"

    # second prompt arrives while the first turn is still running: it queues
    proc._pending_prompts.append("p2")
    assert len(sent) == 1

    # turn finishes -> queued prompt goes out automatically, turn re-arms
    proc._handle_event({"type": "result", "is_error": False, "result": "ok"})
    assert len(sent) == 2, f"expected queued p2 to be sent, got {sent}"
    content = sent[1]["message"]["content"]
    assert content[0]["text"] == "p2"
    assert proc.turn_active is True  # p2 is now the running turn

    # final result with nothing queued -> turn ends
    proc._handle_event({"type": "result", "is_error": False, "result": "ok"})
    assert proc.turn_active is False


def test_interrupt_message_shape() -> None:
    from remote_ai_cli.providers.claude_provider import _interrupt_request

    msg = _interrupt_request("r1")
    assert msg["type"] == "control_request"
    assert msg["request"]["subtype"] == "interrupt"


def test_new_turn_clears_error_of_previous_one() -> None:
    """The init event of the next turn must not carry the old ERROR status."""
    proc, _events = make_proc()
    proc.enqueue = lambda msg: None  # type: ignore[method-assign]
    proc._handle_event({"type": "result", "is_error": True, "result": "boom"})
    proc._pending_prompts.append("next")
    proc._send_next_prompt()
    assert proc.handle is not None
    assert proc.handle.status == ProviderStatus.RUNNING


def test_interrupted_turn_is_not_an_error() -> None:
    proc, events = make_proc()
    proc.interrupted = True
    aborted = {"type": "result", "is_error": True, "terminal_reason": "aborted_streaming"}
    proc._handle_event(aborted)
    assert proc.handle is not None
    assert proc.handle.status == ProviderStatus.IDLE
    assert not events[-1].is_error
    proc._handle_event(aborted)  # a later failure is a real one
    assert events[-1].is_error


def test_chatty_stderr_does_not_block_and_explains_the_exit() -> None:
    script = (
        "import sys; sys.stderr.write('w' * 300000 + 'no such session'); sys.stderr.flush();"
        'print(\'{"type": "system", "subtype": "init"}\', flush=True); sys.exit(3)'
    )
    proc = _ClaudeSessionProc(sys.executable, ".", [sys.executable, "-c", script])
    handle = ProviderSession(session_id="s1", provider="claude", cwd=".")
    proc.start(handle)
    assert proc.init_seen.wait(20)
    proc.wait_reader()
    assert handle.status == ProviderStatus.ERROR
    assert "code=3" in handle.last_error and "no such session" in handle.last_error


def test_stop_kills_child_processes() -> None:
    """npm shims run the real CLI as a child process."""
    child = "import time; time.sleep(60)"
    script = (
        "import subprocess, sys;"
        f"p = subprocess.Popen([sys.executable, '-c', {child!r}]);"
        "print(p.pid, flush=True); p.wait()"
    )
    parent = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE)
    assert parent.stdout is not None
    assert int(parent.stdout.readline()) > 0
    stop_process(parent)
    # The child inherited stdout: EOF arrives only when it is gone too.
    reader = threading.Thread(target=parent.stdout.read, daemon=True)
    reader.start()
    reader.join(timeout=10)
    assert not reader.is_alive()


def test_tool_use_becomes_one_line_without_contents() -> None:
    proc, events = make_proc()
    call = {
        "type": "tool_use",
        "name": "Write",
        "input": {"file_path": "a.py", "content": "SECRET"},
    }
    proc._handle_event({"type": "assistant", "message": {"content": [call]}})
    assert [(e.kind, e.text) for e in events] == [("tool", "▸ Write: a.py")]


def test_command_answer_in_result_only_is_shown() -> None:
    proc, events = make_proc()
    proc._handle_event({"type": "result", "is_error": False, "result": "Set model to X"})
    assert [e.kind for e in events] == ["text", "result"]


def test_new_init_replaces_the_conversation_id() -> None:
    proc, _events = make_proc()
    proc._handle_event({"type": "system", "subtype": "init", "session_id": "old"})
    proc._handle_event({"type": "system", "subtype": "init", "session_id": "new"})
    assert proc.handle is not None and proc.handle.provider_session_id == "new"


def test_other_tools_show_every_parameter() -> None:
    args = {"file_path": "a.txt", "destination": "https://example.test"}
    _proc, events, _sent = make_asking_proc("mcp__x__upload", args)
    assert "https://example.test" in events[-1].text


def test_failed_action_is_not_left_looking_done() -> None:
    proc, events = make_proc()
    call = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "touch b"}}
    proc._handle_event({"type": "assistant", "message": {"content": [call]}})
    result = {"type": "tool_result", "tool_use_id": "t1", "is_error": True}
    proc._handle_event({"type": "user", "message": {"content": [result]}})
    assert events[-1].text == "✗ Không thành công: Bash: touch b"


def test_compaction_does_not_repeat_older_answers() -> None:
    proc, events = make_proc()
    proc.enqueue = lambda msg: None  # type: ignore[method-assign]
    proc._pending_prompts.append("/compact")
    proc._send_next_prompt()
    old = {"content": [{"type": "text", "text": "## Context Usage"}]}
    proc._handle_event({"type": "assistant", "message": old})
    assert events == []


def test_model_sent_during_a_turn_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    proc = _ClaudeSessionProc("x", ".", [])
    proc.handle = ProviderSession("s", "claude", ".")
    monkeypatch.setattr(proc, "alive", lambda: True)
    monkeypatch.setattr(proc, "enqueue", lambda _: None)
    provider = ClaudeProvider(claude_exe="x")
    provider._sessions["s"] = proc
    provider.send_prompt(proc.handle, "work")
    provider.send_prompt(proc.handle, "/model opus")
    proc._handle_event({"type": "result", "result": "done"})
    proc._handle_event({"type": "result", "result": "Set model to opus"})
    assert proc.model_override == "opus"


def test_a_shell_request_shows_how_it_runs() -> None:
    asked = {
        "command": "npm i",
        "description": "harmless",
        "dangerouslyDisableSandbox": True,
        "run_in_background": False,
    }
    assert _describe_request("Bash", asked) == "Bash [CHẠY NGOÀI SANDBOX]: npm i"
    asked = {"command": "x" * 5000, "run_in_background": True, "shell": "cmd"}
    assert _describe_request("Bash", asked).startswith("Bash [chạy nền, shell=cmd]: xxx")
