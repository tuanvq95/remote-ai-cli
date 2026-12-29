"""Claude Code provider adapter (M06) — headless stream-json mode.

Built on verified spike findings (spikes/s3-claude-headless/SPIKE_REPORT.md):
- One long-lived `claude --input-format stream-json --output-format stream-json`
  process per session; prompts are JSON user messages on stdin.
- First prompt creates the provider session; later prompts use
  `--resume <provider_session_id>`... but since we keep ONE process alive,
  resume is only needed when the process died (recovery path).
- Interrupt = `{"type":"control_request",...,"subtype":"interrupt"}` on stdin.
- Binary pipes mandatory on Windows; read via read1() and split lines.
- stdout carries JSON events; stderr is diagnostics only (log stream).

Threading model: per-session worker thread consumes the event stream and
invokes the event callback. send_prompt/interrupt/close enqueue on stdin,
so they never block on the model.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import subprocess
import threading
import time
from typing import Any

from remote_ai_cli.providers.base import (
    EventCallback,
    ProviderEvent,
    ProviderSession,
    ProviderStatus,
)

logger = logging.getLogger(__name__)

DEFAULT_STARTUP_TIMEOUT = 15.0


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
            proc = _ClaudeSessionProc(self._exe, cwd, self._build_args(resume=resume, mode=mode))
            handle = ProviderSession(session_id=session_id, provider=self.name, cwd=cwd)
            proc.start(handle)
            self._sessions[session_id] = proc
            # Wait until CLI emits the init system event (process is ready).
            deadline = time.monotonic() + self._startup_timeout
            while time.monotonic() < deadline:
                if proc.init_seen.is_set():
                    break
                if not proc.alive():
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
        request_id = f"interrupt-{session.session_id}-{int(time.time() * 1000)}"
        proc.enqueue(_interrupt_request(request_id))

    def close(self, session: ProviderSession) -> None:
        with self._lock:
            proc = self._sessions.pop(session.session_id, None)
        if proc is not None:
            proc.stop()
        session.status = ProviderStatus.CLOSED

    def on_event(self, session: ProviderSession, callback: EventCallback) -> None:
        proc = self._sessions.get(session.session_id)
        if proc is not None:
            proc.set_callback(callback)

    def resolve_approval(self, session: ProviderSession, approval_id: str, approve: bool) -> None:
        """Claude headless does not gate on approvals — permission_mode decides.
        Kept as an explicit no-op so the SessionProvider contract is uniform."""

    # --- internals ---------------------------------------------------------------

    def _build_args(self, resume: str | None, mode: str = "") -> list[str]:
        args = [
            self._exe,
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
        self._out_queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._worker: threading.Thread | None = None
        self.init_seen = threading.Event()
        self.handle: ProviderSession | None = None
        self._callback: EventCallback | None = None
        self._lock = threading.Lock()
        self.exit_reason = ""
        self._turn_done = threading.Event()
        self._turn_done.set()
        self._queue_lock = threading.Lock()
        self.turn_active = False
        self._pending_prompts: list[str] = []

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
        self._worker = threading.Thread(target=self._run, daemon=True)
        self._worker.start()

    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def stop(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=5)
            except Exception:
                if self._proc is not None and self._proc.poll() is None:
                    self._proc.kill()
        self._out_queue.put(None)

    def set_callback(self, callback: EventCallback) -> None:
        self._callback = callback

    def enqueue(self, message: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError("claude process not started")
        data = (json.dumps(message) + "\n").encode("utf-8")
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
                self._turn_done.set()
                return
            prompt = self._pending_prompts.pop(0)
        try:
            self.enqueue(_user_message(prompt))
        except Exception as exc:
            self.exit_reason = f"stdin write failed: {exc}"
            with self._queue_lock:
                self._pending_prompts.clear()
                self.turn_active = False
            self._turn_done.set()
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
            code = self._proc.poll() if self._proc else None
            self.exit_reason = self.exit_reason or f"claude process exited (code={code})"
            with self._queue_lock:
                self._pending_prompts.clear()
                self.turn_active = False
            self._turn_done.set()
            if self.handle is not None and self.handle.status != ProviderStatus.CLOSED:
                self.handle.status = ProviderStatus.ERROR
                self.handle.last_error = self.exit_reason
            self._emit(ProviderEvent(kind="system", text=f"[provider] {self.exit_reason}"))
            self._drain_stderr()

    def _drain_stderr(self) -> None:
        if self._proc is None or self._proc.stderr is None:
            return
        try:
            err = self._proc.stderr.read(2000).decode("utf-8", "replace").strip()
        except Exception:
            err = ""
        if err:
            logger.debug("claude stderr: %s", err)
            self._emit(ProviderEvent(kind="log", text=f"[stderr] {err[:2000]}"))

    def _handle_event(self, ev: dict[str, Any]) -> None:
        assert self.handle is not None
        etype = ev.get("type")
        subtype = ev.get("subtype", "")

        # Capture provider session id from the first structured event.
        if ev.get("session_id") and not self.handle.provider_session_id:
            self.handle.provider_session_id = str(ev["session_id"])

        if etype == "system" and subtype == "init":
            self.init_seen.set()
            if self.handle.status in (ProviderStatus.CREATING,):
                self.handle.status = ProviderStatus.IDLE
            self._emit(ProviderEvent(kind="system", text=f"[provider] {subtype}"))
            return

        if etype == "assistant":
            for block in ev.get("message", {}).get("content", []):
                if block.get("type") == "text" and block.get("text"):
                    self.handle.status = ProviderStatus.RUNNING
                    self._emit(ProviderEvent(kind="text", text=block["text"]))
            return

        if etype == "result":
            is_error = bool(ev.get("is_error"))
            text = str(ev.get("result") or "")
            reason = ev.get("terminal_reason") or ev.get("subtype") or ""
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

    def _emit(self, event: ProviderEvent) -> None:
        if self._callback is not None and self.handle is not None:
            self._callback(self.handle, event)

    def wait_turn_done(self, timeout: float) -> bool:
        return self._turn_done.wait(timeout)
