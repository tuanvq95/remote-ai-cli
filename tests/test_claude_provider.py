"""Tests for the Claude adapter's stream-json parsing (no real CLI needed).

Drives _ClaudeSessionProc._handle_event with scripted events — the exact
event shapes captured in spikes/s3-claude-headless (init, assistant, result).
"""

from __future__ import annotations

import subprocess
import sys
import threading

from remote_ai_cli.providers.base import ProviderEvent, ProviderSession, ProviderStatus
from remote_ai_cli.providers.claude_provider import _ClaudeSessionProc
from remote_ai_cli.providers.process import stop_process


def make_proc() -> tuple[_ClaudeSessionProc, list[ProviderEvent]]:
    proc = _ClaudeSessionProc("claude.exe", ".", ["claude.exe"])
    handle = ProviderSession(session_id="s1", provider="claude", cwd=".")
    proc.handle = handle
    events: list[ProviderEvent] = []
    proc.set_callback(lambda h, e: events.append(e))
    return proc, events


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
