"""Claude Code provider adapter (M06) — headless stream-json mode.

Built on verified spike findings (spikes/s3-claude-headless/SPIKE_REPORT.md):
- One long-lived `claude --input-format stream-json --output-format stream-json`
  process per session; prompts are JSON user messages on stdin.
- First prompt creates the provider session; later prompts use
  `--resume <provider_session_id>`... but since we keep ONE process alive,
  resume is only needed when the process died (recovery path).
- Interrupt = `{"type":"control_request",...,"subtype":"interrupt"}` on stdin.
- `--permission-prompt-tool stdio`: a tool call that needs permission arrives as a
  `control_request` (`can_use_tool`) and waits for our `control_response`.
  Without it the CLI denies such calls on its own (verified on 2.1.356).
- Binary pipes mandatory on Windows; read via read1() and split lines.
- stdout carries JSON events; stderr is diagnostics only (kept for exit errors).

Threading model: per-session worker thread consumes the event stream and
invokes the event callback. send_prompt/interrupt/close enqueue on stdin,
so they never block on the model.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
import time
from contextlib import suppress
from typing import Any

from remote_ai_cli.providers.base import (
    MAX_REQUEST_CHARS,
    EventCallback,
    ProviderEvent,
    ProviderSession,
    ProviderStatus,
    clip,
)
from remote_ai_cli.providers.process import StderrTail, stop_process

logger = logging.getLogger(__name__)

DEFAULT_STARTUP_TIMEOUT = 15.0

# Room for what the user must read before approving (the sheet keeps 4000).
MAX_PREVIEW_CHARS = 500


def find_claude_exe() -> str:
    """Locate claude.exe. Spike lesson: call the real binary, not the npm shim."""
    if os.name == "nt":
        direct = os.path.expandvars(
            r"%APPDATA%\npm\node_modules\@anthropic-ai\claude-code\bin\claude.exe"
        )
        if os.path.exists(direct):
            return direct
    found = shutil.which("claude")
    if found:
        return found
    raise FileNotFoundError(
        "claude CLI not found. Install with: npm install -g @anthropic-ai/claude-code"
    )


def _user_message(text: str) -> dict[str, Any]:
    return {
        "type": "user",
        "message": {"role": "user", "content": [{"type": "text", "text": text}]},
    }


def _interrupt_request(request_id: str) -> dict[str, Any]:
    return {
        "type": "control_request",
        "request_id": request_id,
        "request": {"subtype": "interrupt"},
    }


_SHELL_FLAGS = {
    "dangerouslyDisableSandbox": "CHẠY NGOÀI SANDBOX",
    "run_in_background": "chạy nền",
}


def _describe_request(tool: str, tool_input: dict[str, Any]) -> str:
    """What the user is asked to allow. A cut is always announced."""
    if tool in ("Bash", "PowerShell"):
        # Before the command, whose end may be cut. "description" is left out:
        # it is what the AI says about the command, not part of what runs.
        flags = [
            _SHELL_FLAGS.get(key) if value is True and key in _SHELL_FLAGS else f"{key}={value}"
            for key, value in tool_input.items()
            if value and key not in ("command", "description", "timeout")
        ]
        if flags:
            tool += f" [{clip(', '.join(map(str, flags)), MAX_PREVIEW_CHARS)}]"
        body = str(tool_input.get("command") or "")
    elif tool in ("Read", "Write", "Edit") and tool_input.get("file_path"):
        # Only these are known well enough to leave parameters out.
        lines = [str(tool_input["file_path"])]
        if tool_input.get("replace_all"):
            lines.append("(thay tất cả chỗ khớp)")
        for key, label in (("old_string", "- "), ("new_string", "+ "), ("content", "+ ")):
            if tool_input.get(key):
                lines.append(label + clip(str(tool_input[key]), MAX_PREVIEW_CHARS))
        body = "\n".join(lines)
    else:
        body = json.dumps(tool_input, ensure_ascii=False)
    return clip(f"{tool}: {body}", MAX_REQUEST_CHARS)


def _one_line(tool: str, tool_input: dict[str, Any]) -> str:
    """What was done, without file contents."""
    for key in ("command", "file_path", "notebook_path", "pattern", "url", "query"):
        if tool_input.get(key):
            value = str(tool_input[key])
            break
    else:
        value = str(tool_input.get("description") or "")
    first, _, rest = value.partition("\n")
    return f"▸ {tool}: {clip(first, 200)}" + (" …" if rest else "")


def _control_response(request_id: str, response: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "control_response",
        "response": {"subtype": "success", "request_id": request_id, "response": response},
    }


class ClaudeProvider:
    """SessionProvider implementation for Claude Code CLI (headless mode)."""

    name = "claude"

    def __init__(
        self,
        claude_exe: str | None = None,
        permission_mode: str = "",
        allowed_tools: list[str] | None = None,
        startup_timeout: float = DEFAULT_STARTUP_TIMEOUT,
    ) -> None:
        self._exe = claude_exe or find_claude_exe()
        self._permission_mode = permission_mode
        self._allowed_tools = allowed_tools or []
        self._startup_timeout = startup_timeout
        self._sessions: dict[str, _ClaudeSessionProc] = {}
        # /model choices, so a restart (/mode, /clear) keeps them.
        self._models: dict[str, str] = {}
        self._lock = threading.Lock()

    # --- SessionProvider API --------------------------------------------------

    def start(
        self, session_id: str, cwd: str, resume: str | None = None, mode: str = ""
    ) -> ProviderSession:
        with self._lock:
            existing = self._sessions.get(session_id)
            if existing is not None and existing.handle is not None and existing.alive():
                return existing.handle
            # B8/M12: when a provider session id is known (agent restarted),
            # `--resume` reattaches to the conversation instead of losing it.
            args = self._build_args(resume=resume, mode=mode)
            if session_id in self._models:
                args += ["--model", self._models[session_id]]
            proc = _ClaudeSessionProc(self._exe, cwd, args)
            handle = ProviderSession(session_id=session_id, provider=self.name, cwd=cwd)
            proc.start(handle)
            self._sessions[session_id] = proc
            # Wait until CLI emits the init system event (process is ready).
            deadline = time.monotonic() + self._startup_timeout
            while time.monotonic() < deadline:
                if proc.init_seen.is_set():
                    break
                if not proc.alive():
                    proc.wait_reader()  # it sets exit_reason
                    handle.status = ProviderStatus.ERROR
                    handle.last_error = proc.exit_reason or "claude exited during startup"
                    break
                time.sleep(0.05)
            # The CLI may stay silent until the first prompt: alive means ready.
            if handle.status == ProviderStatus.CREATING and proc.alive():
                handle.status = ProviderStatus.IDLE
            return handle

    def send_prompt(self, session: ProviderSession, prompt: str) -> None:
        proc = self._require(session.session_id)
        if proc.handle is None or proc.handle.status == ProviderStatus.CLOSED:
            raise RuntimeError(f"Session {session.session_id} is closed")
        with proc._queue_lock:
            proc._pending_prompts.append(prompt)
            first = not proc.turn_active
            if first:
                proc.turn_active = True
        if first:
            proc._send_next_prompt()

    def interrupt(self, session: ProviderSession) -> None:
        proc = self._sessions.get(session.session_id)
        if proc is None or not proc.alive():
            return
        proc.interrupted = proc.turn_active
        proc.deny_all_requests("The user stopped the turn.")
        request_id = f"interrupt-{session.session_id}-{int(time.time() * 1000)}"
        proc.enqueue(_interrupt_request(request_id))

    def close(self, session: ProviderSession) -> None:
        with self._lock:
            proc = self._sessions.pop(session.session_id, None)
        if proc is not None:
            if proc.model_override:
                self._models[session.session_id] = proc.model_override
            proc.stop()
        session.status = ProviderStatus.CLOSED

    def info(self, session: ProviderSession) -> str:
        proc = self._sessions.get(session.session_id)
        return proc.usage_line() if proc is not None else ""

    def on_event(self, session: ProviderSession, callback: EventCallback) -> None:
        proc = self._sessions.get(session.session_id)
        if proc is not None:
            proc.set_callback(callback)

    def resolve_approval(self, session: ProviderSession, approval_id: str, approve: bool) -> None:
        """Answer a pending `can_use_tool` request."""
        self._require(session.session_id).answer_request(approval_id, approve)

    def has_pending_approval(self, session: ProviderSession) -> bool:
        proc = self._sessions.get(session.session_id)
        return proc is not None and proc.has_requests()

    # --- internals ---------------------------------------------------------------

    def _build_args(self, resume: str | None, mode: str = "") -> list[str]:
        args = [
            self._exe,
            "-p",
            "--permission-prompt-tool",
            "stdio",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--verbose",
        ]
        if resume:
            args += ["--resume", resume]
        permission_mode = mode or self._permission_mode
        if permission_mode:
            args += ["--permission-mode", permission_mode]
        if self._allowed_tools:
            args += ["--allowedTools", " ".join(self._allowed_tools)]
        return args

    def _require(self, session_id: str) -> _ClaudeSessionProc:
        proc = self._sessions.get(session_id)
        if proc is None or not proc.alive():
            raise RuntimeError(f"No live claude process for session {session_id}")
        return proc


class _ClaudeSessionProc:
    """One CLI process + its reader thread. Not thread-safe for spawning."""

    def __init__(self, exe: str, cwd: str, args: list[str]) -> None:
        self._exe = exe
        self._cwd = cwd
        self._args = args
        self._proc: subprocess.Popen[bytes] | None = None
        self._stderr: StderrTail | None = None
        self._worker: threading.Thread | None = None
        self.init_seen = threading.Event()
        self.handle: ProviderSession | None = None
        self._callback: EventCallback | None = None
        # The main thread and the reader thread both write to stdin.
        self._write_lock = threading.Lock()
        self.exit_reason = ""
        self._queue_lock = threading.Lock()
        self.turn_active = False
        self.interrupted = False
        self._pending_prompts: list[str] = []
        # Unanswered permission requests: request id -> tool input.
        self._requests: dict[str, dict[str, Any]] = {}
        self.model = ""
        self.requested_model = ""
        self.model_override = ""
        self._context_tokens = 0
        self._cost = 0.0
        self._said_something = False
        self._command = ""  # first word of the prompt in flight
        self._tool_lines: dict[str, str] = {}  # tool_use id -> line shown for it

    def usage_line(self) -> str:
        parts = []
        if self.model:
            parts.append(f"model {self.model}")
        if self._context_tokens:
            parts.append(f"ngữ cảnh {self._context_tokens:,} token")
        if self._cost:
            parts.append(f"chi phí ${self._cost:.4f}")
        return " · ".join(parts)

    # --- permission requests -------------------------------------------------

    def has_requests(self) -> bool:
        with self._queue_lock:
            return bool(self._requests)

    def _take_request(self, request_id: str) -> dict[str, Any] | None:
        with self._queue_lock:
            tool_input = self._requests.pop(request_id, None)
            idle = not self._requests
        waiting = self.handle is not None and self.handle.status == ProviderStatus.PENDING_APPROVAL
        if tool_input is not None and idle and waiting:
            assert self.handle is not None
            self.handle.status = ProviderStatus.RUNNING
        return tool_input

    def answer_request(self, request_id: str, approve: bool, reason: str = "") -> None:
        tool_input = self._take_request(request_id)
        if tool_input is None:
            raise RuntimeError(f"Permission request {request_id} is no longer pending")
        if approve:
            response = {"behavior": "allow", "updatedInput": tool_input}
        else:
            response = {"behavior": "deny", "message": reason or "The user denied this action."}
        self.enqueue(_control_response(request_id, response))

    def deny_all_requests(self, reason: str) -> None:
        with self._queue_lock:
            request_ids = list(self._requests)
        for request_id in request_ids:
            try:
                self.answer_request(request_id, False, reason)
            except Exception as exc:
                logger.warning("Denying %s failed: %s", request_id, exc)
            self._emit(ProviderEvent(kind="approval_cancelled", text="", approval_id=request_id))

    def _handle_control_request(self, ev: dict[str, Any]) -> None:
        assert self.handle is not None
        request_id = str(ev.get("request_id") or "")
        request = ev.get("request") or {}
        if request.get("subtype") != "can_use_tool":
            # Never leave the CLI waiting for an answer we cannot give.
            self.enqueue(
                {
                    "type": "control_response",
                    "response": {
                        "subtype": "error",
                        "request_id": request_id,
                        "error": "unsupported control request",
                    },
                }
            )
            return
        tool = str(request.get("tool_name") or "")
        tool_input = request.get("input") or {}
        if tool == "AskUserQuestion":
            # /ok cannot carry an answer: have the question asked as plain text.
            message = "Ask the question as plain text in your reply."
            self.enqueue(_control_response(request_id, {"behavior": "deny", "message": message}))
            return
        with self._queue_lock:
            self._requests[request_id] = tool_input
        self.handle.status = ProviderStatus.PENDING_APPROVAL
        self._emit(
            ProviderEvent(
                kind="approval_request",
                text=_describe_request(tool, tool_input),
                approval_id=request_id,
                approval_kind=tool,
            )
        )

    # --- lifecycle ---------------------------------------------------------

    def start(self, handle: ProviderSession) -> None:
        self.handle = handle
        # Never fall back to the agent's own directory: it holds .env.
        if not os.path.isdir(self._cwd):
            raise FileNotFoundError(f"working dir does not exist: {self._cwd}")
        self._proc = subprocess.Popen(
            self._args,
            cwd=self._cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert self._proc.stderr is not None
        self._stderr = StderrTail(self._proc.stderr)
        self._worker = threading.Thread(target=self._run, daemon=True)
        self._worker.start()

    def wait_reader(self) -> None:
        if self._worker is not None:
            self._worker.join(timeout=5)

    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def stop(self) -> None:
        if self._proc is not None:
            stop_process(self._proc)

    def set_callback(self, callback: EventCallback) -> None:
        self._callback = callback

    def enqueue(self, message: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError("claude process not started")
        data = (json.dumps(message) + "\n").encode("utf-8")
        with self._write_lock:
            self._proc.stdin.write(data)
            self._proc.stdin.flush()

    def _send_next_prompt(self) -> None:
        """Deliver the next queued prompt, or end the turn if none remain.

        Prompts are serialized: one in-flight turn at a time. Extra prompts
        received mid-turn wait in _pending_prompts and go out on the result
        event (multi-prompt into one session, E2E-07).
        """
        with self._queue_lock:
            if not self._pending_prompts:
                self.turn_active = False
                return
            prompt = self._pending_prompts.pop(0)
        words = prompt.split()
        self._command = words[0] if words else ""
        # Set when it is sent: the end of the turn before it clears this.
        self.requested_model = words[1] if len(words) == 2 and words[0] == "/model" else ""
        if self.handle is not None:
            # Also clears the ERROR left by a failed turn: this is a new one.
            self.handle.status = ProviderStatus.RUNNING
        try:
            self.enqueue(_user_message(prompt))
        except Exception as exc:
            self.exit_reason = f"stdin write failed: {exc}"
            with self._queue_lock:
                self._pending_prompts.clear()
                self.turn_active = False
            if self.handle is not None:
                self.handle.status = ProviderStatus.ERROR
                self.handle.last_error = self.exit_reason
            self._emit(ProviderEvent(kind="system", text=f"[provider] {self.exit_reason}"))

    # --- reader/worker ------------------------------------------------------

    def _run(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        # read1 avoids the internal-buffer stall of readline() (spike finding);
        # IO[bytes] typing lacks read1, hence the getattr dance.
        read1 = getattr(self._proc.stdout, "read1", None) or self._proc.stdout.read
        buf = b""
        try:
            while True:
                chunk = read1(4096)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    text = line.decode("utf-8", "replace").strip()
                    if not text.startswith("{"):
                        continue
                    try:
                        ev = json.loads(text)
                    except json.JSONDecodeError:
                        continue
                    self._handle_event(ev)
        except Exception as exc:  # reader death must not hang the agent
            self.exit_reason = f"reader error: {exc}"
            logger.warning("claude reader thread error: %s", exc)
        finally:
            # stdout is closed, so the process is exiting: reap it for the code.
            code: int | None = None
            with suppress(subprocess.TimeoutExpired):
                code = self._proc.wait(timeout=5)
            err = self._stderr.text() if self._stderr is not None else ""
            self.exit_reason = self.exit_reason or (
                f"claude process exited (code={code})" + (f": {err}" if err else "")
            )
            with self._queue_lock:
                self._pending_prompts.clear()
                self._requests.clear()
                self.turn_active = False
            if self.handle is not None and self.handle.status != ProviderStatus.CLOSED:
                self.handle.status = ProviderStatus.ERROR
                self.handle.last_error = self.exit_reason
            self._emit(ProviderEvent(kind="system", text=f"[provider] {self.exit_reason}"))

    def _handle_event(self, ev: dict[str, Any]) -> None:
        assert self.handle is not None
        etype = ev.get("type")
        subtype = ev.get("subtype", "")

        # Capture provider session id from the first structured event.
        # A later init may carry a new id (the CLI switched conversations).
        if ev.get("session_id") and (
            not self.handle.provider_session_id or (etype == "system" and subtype == "init")
        ):
            self.handle.provider_session_id = str(ev["session_id"])

        if etype == "system" and subtype == "init":
            self.init_seen.set()
            self.model = str(ev.get("model") or self.model)
            if self.handle.status in (ProviderStatus.CREATING,):
                self.handle.status = ProviderStatus.IDLE
            self._emit(ProviderEvent(kind="system", text=f"[provider] {subtype}"))
            return

        if etype == "system" and subtype == "compact_boundary":
            meta = ev.get("compact_metadata") or {}
            text = f"▸ Đã nén ngữ cảnh: {meta.get('pre_tokens')} → {meta.get('post_tokens')} token"
            self._context_tokens = int(meta.get("post_tokens") or 0)
            self._said_something = True
            self._emit(ProviderEvent(kind="tool", text=text))
            return

        if etype == "control_request":
            self._handle_control_request(ev)
            return

        if etype == "control_cancel_request":
            request_id = str(ev.get("request_id") or "")
            if self._take_request(request_id) is not None:
                self._emit(
                    ProviderEvent(kind="approval_cancelled", text="", approval_id=request_id)
                )
            return

        if etype == "user" and not ev.get("isReplay"):
            self._report_failed_tools(ev.get("message", {}).get("content"))
            return

        if etype == "assistant":
            # While compacting, the CLI repeats older command output (/context).
            if self._command == "/compact":
                return
            usage = ev.get("message", {}).get("usage") or {}
            tokens = sum(
                int(usage.get(k) or 0)
                for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
            )
            self._context_tokens = tokens or self._context_tokens
            for block in ev.get("message", {}).get("content", []):
                if block.get("type") == "tool_use":
                    self._said_something = True
                    line = _one_line(str(block.get("name")), block.get("input") or {})
                    self._tool_lines[str(block.get("id") or "")] = line
                    self._emit(ProviderEvent(kind="tool", text=line))
                if block.get("type") == "text" and block.get("text"):
                    self._said_something = True
                    if not self.has_requests():
                        self.handle.status = ProviderStatus.RUNNING
                    self._emit(ProviderEvent(kind="text", text=block["text"]))
            return

        if etype == "result":
            is_error = bool(ev.get("is_error"))
            text = str(ev.get("result") or "")
            reason = ev.get("terminal_reason") or ev.get("subtype") or ""
            self._cost = float(ev.get("total_cost_usd") or self._cost)
            if self.requested_model and text.startswith("Set model to"):
                self.model_override = self.model = self.requested_model
            self.requested_model = ""
            # Local commands (/model, /context) answer only in the result.
            if text and not is_error and not self._said_something:
                self._emit(ProviderEvent(kind="text", text=text))
            self._said_something = False
            if is_error and self.interrupted:
                # /stop: the CLI reports an error, but the session is fine.
                is_error = False
                text = "[turn interrupted]"
            self.interrupted = False
            with self._queue_lock:
                self._requests.clear()  # nothing survives the end of a turn
            if is_error:
                self.handle.status = ProviderStatus.ERROR
                self.handle.last_error = f"{reason}: {text[:500]}"
            else:
                self.handle.status = ProviderStatus.IDLE
                self.handle.last_error = ""
            self._emit(
                ProviderEvent(
                    kind="result",
                    text=text,
                    is_result=True,
                    is_error=is_error,
                    provider_session_id=self.handle.provider_session_id,
                )
            )
            # More prompts queued mid-turn? Deliver the next one now.
            self._send_next_prompt()

    def _report_failed_tools(self, content: Any) -> None:
        """The "▸" line is written before the action runs: say when it did not."""
        for block in content if isinstance(content, list) else []:
            if block.get("type") != "tool_result":
                continue
            line = self._tool_lines.pop(str(block.get("tool_use_id") or ""), "")
            if line and block.get("is_error"):
                text = f"✗ Không thành công: {line.removeprefix('▸ ')}"
                self._emit(ProviderEvent(kind="tool", text=text))

    def _emit(self, event: ProviderEvent) -> None:
        if self._callback is not None and self.handle is not None:
            self._callback(self.handle, event)
