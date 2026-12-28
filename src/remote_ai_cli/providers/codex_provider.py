"""Codex provider adapter (M07) — codex app-server JSON-RPC over stdio.

Built on spike findings (spikes/s6-codex-app-server/SPIKE_REPORT.md):
- One `codex app-server` process serves ALL sessions (multi-thread server);
  each provider session maps to one threadId.
- Wire format: newline-delimited JSON-RPC 2.0 (id + method + params).
- Handshake: initialize request + `notifications/initialized` notification.
- thread/start creates a thread; turn/start runs a prompt; turn/interrupt
  aborts the running turn; thread/status/changed drives ProviderStatus.
- Mid-turn approvals (approvalPolicy="on-request") arrive as server->client
  requests (item/commandExecution/requestApproval etc.) and must be answered
  with a JSON-RPC result {"decision": ...} — wired to M11 via
  ProviderEvent(kind="approval_request") + resolve_approval().
- provider_session_id = threadId, enabling thread/resume recovery (M12).

Threading: one reader thread for the process. send_prompt/interrupt/resolve
write to stdin under a lock; responses correlate by request id.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from remote_ai_cli.providers.base import (
    EventCallback,
    ProviderEvent,
    ProviderSession,
    ProviderStatus,
)

logger = logging.getLogger(__name__)

DEFAULT_STARTUP_TIMEOUT = 20.0

# Server->client approval requests we know how to answer (spike report §4).
APPROVAL_METHODS = {
    "item/commandExecution/requestApproval": "command",
    "item/fileChange/requestApproval": "file_change",
    "applyPatchApproval": "file_change",
    "execCommandApproval": "command",
    "item/permissions/requestApproval": "permissions",
}


def find_codex_exe() -> str:
    """Locate the codex CLI. npm shim first, then PATH."""
    if os.name == "nt":
        shim = os.path.expandvars(r"%APPDATA%\npm\codex.cmd")
        if os.path.exists(shim):
            return shim
    found = shutil.which("codex")
    if found:
        return found
    raise FileNotFoundError("codex CLI not found. Install with: npm install -g @openai/codex")


@dataclass
class _PendingRequest:
    """A JSON-RPC request we sent and are waiting on."""

    method: str
    response: threading.Event = field(default_factory=threading.Event)
    result: dict[str, Any] | None = None
    error: str = ""


@dataclass
class _SessionEntry:
    handle: ProviderSession
    callback: EventCallback | None = None


class CodexProvider:
    """SessionProvider implementation over `codex app-server` (JSON-RPC)."""

    name = "codex"

    def __init__(
        self,
        codex_exe: str | None = None,
        approval_policy: str = "never",
        sandbox: str = "workspace-write",
        model: str = "",
        startup_timeout: float = DEFAULT_STARTUP_TIMEOUT,
        approval_timeout: float = 300.0,
    ) -> None:
        self._exe = codex_exe or find_codex_exe()
        self._approval_policy = approval_policy
        self._sandbox = sandbox
        self._model = model
        self._startup_timeout = startup_timeout
        self._approval_timeout = approval_timeout
        self._server: _CodexServer | None = None
        self._lock = threading.Lock()
        # session_id -> threadId (provider session id)
        self._threads: dict[str, str] = {}

    # --- shared server lifecycle ------------------------------------------------

    def _ensure_server(self) -> _CodexServer:
        with self._lock:
            if self._server is None or not self._server.alive():
                server = _CodexServer(self._exe, startup_timeout=self._startup_timeout)
                server.start()
                self._server = server
            return self._server

    # --- SessionProvider API --------------------------------------------------

    def start(self, session_id: str, cwd: str) -> ProviderSession:
        server = self._ensure_server()
        handle = ProviderSession(session_id=session_id, provider=self.name, cwd=cwd)
        handle.provider_session_id = self._threads.get(session_id)
        params: dict[str, Any] = {"cwd": cwd, "approvalPolicy": self._approval_policy}
        if self._sandbox:
            params["sandbox"] = self._sandbox
        if self._model:
            params["model"] = self._model
        try:
            if handle.provider_session_id:
                # Recovery path (M12): reattach to the existing thread.
                result = server.request("thread/resume", {"threadId": handle.provider_session_id})
            else:
                result = server.request("thread/start", params)
            thread = (result or {}).get("thread") or {}
            thread_id = str(thread.get("id") or thread.get("sessionId") or "")
            if not thread_id:
                raise RuntimeError(f"thread/start returned no thread id: {result}")
            handle.provider_session_id = thread_id
            self._threads[session_id] = thread_id
            handle.status = ProviderStatus.IDLE
            server.attach(session_id, handle)
        except Exception as exc:
            handle.status = ProviderStatus.ERROR
            handle.last_error = str(exc)
        return handle

    def send_prompt(self, session: ProviderSession, prompt: str) -> None:
        server = self._require_server()
        thread_id = self._thread_id(session)
        if not thread_id:
            raise RuntimeError(f"No codex thread for session {session.session_id}")
        params: dict[str, Any] = {
            "threadId": thread_id,
            "input": [{"type": "text", "text": prompt}],
        }
        # Fire-and-forget from the caller's view; events arrive via callbacks.
        server.request_async("turn/start", params)

    def interrupt(self, session: ProviderSession) -> None:
        server = self._require_server()
        thread_id = self._thread_id(session)
        if not thread_id:
            return
        turn_id = server.current_turn_id(thread_id)
        if not turn_id:
            return  # nothing running; interrupt is a no-op
        server.request_async("turn/interrupt", {"threadId": thread_id, "turnId": turn_id})

    def close(self, session: ProviderSession) -> None:
        server = self._server
        if server is not None:
            server.detach(session.session_id)
        self._threads.pop(session.session_id, None)
        session.status = ProviderStatus.CLOSED

    def on_event(self, session: ProviderSession, callback: EventCallback) -> None:
        server = self._require_server()
        server.set_callback(session.session_id, callback)

    def resolve_approval(self, session: ProviderSession, approval_id: str, approve: bool) -> None:
        """Answer a pending provider approval request (M11 integration)."""
        server = self._require_server()
        decision = "accept" if approve else "decline"
        server.respond(approval_id, {"decision": decision})

    # --- internals ---------------------------------------------------------------

    def _thread_id(self, session: ProviderSession) -> str:
        return session.provider_session_id or self._threads.get(session.session_id, "")

    def _require_server(self) -> _CodexServer:
        with self._lock:
            server = self._server
        if server is None or not server.alive():
            raise RuntimeError("codex app-server is not running")
        return server


class _CodexServer:
    """One app-server process: JSON-RPC correlation + notification dispatch."""

    def __init__(self, exe: str, startup_timeout: float) -> None:
        self._exe = exe
        self._startup_timeout = startup_timeout
        self._proc: subprocess.Popen[bytes] | None = None
        self._writer_lock = threading.Lock()
        self._next_id = 0
        self._id_lock = threading.Lock()
        self._pending: dict[str | int, _PendingRequest] = {}
        self._pending_lock = threading.Lock()
        self._sessions: dict[str, _SessionEntry] = {}
        self._sessions_lock = threading.Lock()
        # threadId -> current turnId (for interrupt)
        self._turns: dict[str, str] = {}
        self._turns_lock = threading.Lock()
        self.ready = threading.Event()
        self.exit_reason = ""

    # --- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        args = [self._exe, "app-server"]
        # npm shim (.cmd) needs a shell on Windows (spike finding).
        use_shell = os.name == "nt" and self._exe.endswith(".cmd")
        self._proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=use_shell,
        )
        init_id = self._new_id()
        pending = _PendingRequest(method="initialize")
        with self._pending_lock:
            self._pending[init_id] = pending
        self._send(
            {
                "id": init_id,
                "method": "initialize",
                "params": {
                    "clientInfo": {"name": "remote-ai-cli", "title": "RAI", "version": "0.1.0"}
                },
            }
        )
        deadline = time.monotonic() + self._startup_timeout
        # Windows lesson (spike s6): reading the shim's pipe from a thread
        # before the first write can deadlock — do the handshake read inline
        # first, then hand the pipe over to the reader thread.
        while not self.ready.is_set():
            line = self._read_line_blocking(deadline)
            if line is None:
                raise RuntimeError(
                    "codex app-server handshake timed out"
                    + (f": {self.exit_reason}" if self.exit_reason else "")
                )
            self._handle_line(line)
        threading.Thread(target=self._run, daemon=True).start()
        self._send({"method": "notifications/initialized", "params": {}})

    def _read_line_blocking(self, deadline: float) -> bytes | None:
        """Read one line from stdout, honoring the deadline. Inline (main thread)."""
        assert self._proc is not None and self._proc.stdout is not None
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                self.exit_reason = self.exit_reason or f"exited (code={self._proc.returncode})"
                return None
            chunk = self._proc.stdout.readline()
            if chunk:
                return chunk
            # readline returned b"" but process alive — spurious; keep trying.
            if time.monotonic() >= deadline:
                break
        return None

    def _handle_line(self, line: bytes) -> None:
        text = line.decode("utf-8", "replace").strip()
        if not text:
            return
        try:
            msg = json.loads(text)
        except json.JSONDecodeError:
            return
        self._dispatch(msg)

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

    # --- JSON-RPC plumbing ----------------------------------------------------
