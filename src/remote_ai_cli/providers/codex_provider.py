"""Codex provider adapter (M07) — codex app-server JSON-RPC over stdio.

Built on spike findings (spikes/s6-codex-app-server/SPIKE_REPORT.md):
- One `codex app-server` process serves ALL sessions (multi-thread server);
  each provider session maps to one threadId.
- Wire format: newline-delimited JSON-RPC 2.0 (id + method + params).
- Handshake: initialize request + `initialized` notification.
- thread/start creates a thread; turn/start runs a prompt; turn/interrupt
  aborts the running turn; thread/status/changed drives ProviderStatus.
- Mid-turn approvals (approvalPolicy="on-request") arrive as server->client
  requests (item/commandExecution/requestApproval etc.) and must be answered
  with a JSON-RPC result (shape depends on the method) — wired to M11 via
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
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

from remote_ai_cli.providers.base import (
    EventCallback,
    ProviderEvent,
    ProviderSession,
    ProviderStatus,
)
from remote_ai_cli.providers.process import StderrTail, stop_process

logger = logging.getLogger(__name__)

DEFAULT_STARTUP_TIMEOUT = 20.0
MAX_APPROVAL_DETAIL = 4000  # AgentCore and ApprovalManager persist at most this much.

# Server->client approval requests we know how to answer (spike report §4).
APPROVAL_METHODS = {
    "item/commandExecution/requestApproval": "command",
    "item/fileChange/requestApproval": "file_change",
    "item/permissions/requestApproval": "permissions",
}


def _nonblank_text(value: Any) -> str:
    return value if isinstance(value, str) and value.strip() else ""


def _permission_scope(permissions: Any) -> str:
    """Render the same permission profile we would send back to Codex."""
    if not isinstance(permissions, dict) or permissions.keys() - {"network", "fileSystem"}:
        return ""
    network = permissions.get("network")
    files = permissions.get("fileSystem")
    if not (network or files):
        return ""
    if network is not None and (
        not isinstance(network, dict)
        or network.keys() - {"enabled"}
        or (network.get("enabled") is not None and not isinstance(network.get("enabled"), bool))
    ):
        return ""
    if files is not None:
        fields = {"read", "write", "entries", "globScanMaxDepth"}
        if not isinstance(files, dict) or files.keys() - fields:
            return ""
        for access in ("read", "write"):
            paths = files.get(access)
            if paths is not None and (
                not isinstance(paths, list) or not all(_nonblank_text(path) for path in paths)
            ):
                return ""
        entries = files.get("entries")
        if entries is not None and (
            not isinstance(entries, list)
            or not all(
                isinstance(entry, dict)
                and entry.get("access") in ("read", "write", "deny")
                and isinstance(entry.get("path"), dict)
                for entry in entries
            )
        ):
            return ""
    return json.dumps(permissions, ensure_ascii=False, indent=2)


def _file_change_scope(changes: Any) -> str:
    """Describe affected paths and operations without retaining the patch contents."""
    if not isinstance(changes, list) or not changes:
        return ""
    operations = {"add": "Thêm", "delete": "Xóa", "update": "Sửa"}
    lines = []
    for change in changes:
        if not isinstance(change, dict):
            return ""
        path = _nonblank_text(change.get("path"))
        kind = change.get("kind")
        if not isinstance(kind, dict) or kind.keys() - {"type", "move_path"}:
            return ""
        operation = operations.get(_nonblank_text(kind.get("type")))
        if not (path and operation):
            return ""
        line = f"{operation}: {json.dumps(path, ensure_ascii=False)}"
        move = kind.get("move_path")
        if move is not None:
            if not _nonblank_text(move):
                return ""
            line += f" → {json.dumps(move, ensure_ascii=False)}"
        lines.append(line)
    return "\n".join(lines)


def _approval_description(kind: str, params: dict[str, Any], item: dict[str, str]) -> str:
    if kind == "permissions":
        scope = _permission_scope(params.get("permissions"))
        if not scope:
            return ""
        parts = ["Quyền Codex xin thêm (chỉ lượt này):", scope]
    elif kind == "file_change":
        if item.get("type") != "fileChange" or not item.get("scope"):
            return ""
        parts = ["Thay đổi tệp Codex xin duyệt:", item["scope"]]
        grant_root = params.get("grantRoot")
        if grant_root is not None:
            if not _nonblank_text(grant_root):
                return ""
            root = json.dumps(grant_root, ensure_ascii=False)
            parts.append(f"Gốc xin quyền ghi cho phiên này: {root}")
    else:
        network = params.get("networkApprovalContext")
        if network is not None:
            if not isinstance(network, dict) or not (
                _nonblank_text(network.get("host")) and _nonblank_text(network.get("protocol"))
            ):
                return ""
            parts = [f"Đích mạng Codex xin duyệt: {json.dumps(network, ensure_ascii=False)}"]
        else:
            action = params.get("kind") or "command"
            if action not in ("command", "humanCommand", "writeStdin"):
                return ""
            command = _nonblank_text(params.get("command"))
            if (
                not command
                and action == "command"
                and not params.get("approvalId")
                and item.get("type") == "commandExecution"
            ):
                command = item["command"]
            if not command:
                return ""
            label = "Dữ liệu gửi vào terminal" if action == "writeStdin" else "Lệnh Codex xin duyệt"
            parts = [f"{label}: {json.dumps(command, ensure_ascii=False)}"]
        extra = params.get("additionalPermissions")
        if extra is not None and extra != {}:
            scope = _permission_scope(extra)
            if not scope:
                return ""
            parts.extend(("Quyền bổ sung cho lệnh này:", scope))

    cwd = _nonblank_text(params.get("cwd")) or item.get("cwd", "")
    if cwd:
        parts.append(f"Thư mục làm việc: {json.dumps(cwd, ensure_ascii=False)}")
    if environment := _nonblank_text(params.get("environmentId")):
        parts.append(f"Môi trường: {json.dumps(environment, ensure_ascii=False)}")
    if reason := _nonblank_text(params.get("reason")):
        parts.append(f"Lý do: {json.dumps(reason, ensure_ascii=False)}")
    return "\n".join(parts)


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
    # Set for requests nobody waits on: called with the error message.
    on_error: Callable[[str], None] | None = None


@dataclass
class _SessionEntry:
    handle: ProviderSession
    callback: EventCallback | None = None
    # One turn at a time; later prompts wait here for turn/completed.
    prompts: deque[str] = field(default_factory=deque)
    turn_active: bool = False
    model: str = ""  # /model choice, applied from the next turn
    default_model: str = ""
    context_tokens: int = 0
    context_window: int = 0
    # (turn ID, item ID) -> metadata for approval, scoped to this thread.
    approval_items: dict[tuple[str, str], dict[str, str]] = field(default_factory=dict)


@dataclass(frozen=True)
class _ServerApproval:
    owner: ProviderSession
    turn_id: str
    request: dict[str, Any]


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
    ) -> None:
        self._exe = codex_exe or find_codex_exe()
        self._approval_policy = approval_policy
        self._models: dict[str, str] = {}
        self._sandbox = sandbox
        self._model = model
        self._startup_timeout = startup_timeout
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

    def start(
        self, session_id: str, cwd: str, resume: str | None = None, mode: str = ""
    ) -> ProviderSession:
        server = self._ensure_server()
        handle = ProviderSession(session_id=session_id, provider=self.name, cwd=cwd)
        # B8/M12: the caller (SessionManager._resume) passes the persisted
        # provider session id; in-memory map is a fallback within one process.
        handle.provider_session_id = resume or self._threads.get(session_id) or None
        params: dict[str, Any] = {"cwd": cwd, "approvalPolicy": self._approval_policy}
        if mode or self._sandbox:
            params["sandbox"] = mode or self._sandbox
        model = self._models.get(session_id) or self._model
        if model:
            params["model"] = model
        try:
            if handle.provider_session_id:
                # Recovery path (M12): reattach to the existing thread.
                result = server.request(
                    "thread/resume", {"threadId": handle.provider_session_id, **params}
                )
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
            server.set_models(
                session_id,
                self._models.get(session_id, ""),
                str((result or {}).get("model") or model),
            )
        except Exception as exc:
            handle.status = ProviderStatus.ERROR
            handle.last_error = str(exc)
        return handle

    def send_prompt(self, session: ProviderSession, prompt: str) -> None:
        server = self._require_server()
        # Fire-and-forget from the caller's view; events arrive via callbacks.
        server.submit_prompt(session.session_id, prompt)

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
        chosen = session.extra.get("model_override")
        if chosen:
            self._models[session.session_id] = str(chosen)
        session.status = ProviderStatus.CLOSED

    def info(self, session: ProviderSession) -> str:
        server = self._server
        return server.usage_line(session.session_id) if server is not None else ""

    def on_event(self, session: ProviderSession, callback: EventCallback) -> None:
        server = self._require_server()
        server.set_callback(session.session_id, callback)

    def resolve_approval(self, session: ProviderSession, approval_id: str, approve: bool) -> None:
        """Answer a pending provider approval request (M11 integration)."""
        self._require_server().answer_approval(session, approval_id, approve)

    def has_pending_approval(self, session: ProviderSession) -> bool:
        server = self._server
        return server is not None and server.has_pending_approval(session)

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
        # str(id) -> pending approval request, kept whole: the reply echoes the
        # id with its original type and its shape depends on the method.
        self._approvals: dict[str, _ServerApproval] = {}
        self._approvals_lock = threading.Lock()
        self._stderr: StderrTail | None = None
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
        assert self._proc.stderr is not None
        self._stderr = StderrTail(self._proc.stderr)
        # readline() below cannot time out by itself: stopping the process
        # closes the pipe and unblocks it.
        watchdog = threading.Timer(self._startup_timeout, self.stop)
        watchdog.daemon = True
        watchdog.start()
        try:
            self._handshake()
        except Exception:
            self.stop()
            raise
        finally:
            watchdog.cancel()
        threading.Thread(target=self._run, daemon=True).start()
        self._send({"method": "initialized"})

    def _handshake(self) -> None:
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
        if self._proc is not None:
            stop_process(self._proc)

    # --- JSON-RPC plumbing ----------------------------------------------------

    def _new_id(self) -> int:
        with self._id_lock:
            self._next_id += 1
            return self._next_id

    def _send(self, message: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError("codex app-server not started")
        data = (json.dumps(message) + "\n").encode("utf-8")
        with self._writer_lock:
            self._proc.stdin.write(data)
            self._proc.stdin.flush()

    def request(self, method: str, params: dict[str, Any], timeout: float = 30.0) -> dict[str, Any]:
        req_id = self._new_id()
        pending = _PendingRequest(method=method)
        with self._pending_lock:
            self._pending[req_id] = pending
        self._send({"id": req_id, "method": method, "params": params})
        if not pending.response.wait(timeout):
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise TimeoutError(f"codex {method} timed out after {timeout}s")
        if pending.error:
            raise RuntimeError(f"codex {method} failed: {pending.error}")
        return pending.result or {}

    def request_async(
        self,
        method: str,
        params: dict[str, Any],
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        """Send a request without waiting (turn/start, turn/interrupt)."""
        req_id = self._new_id()
        with self._pending_lock:
            self._pending[req_id] = _PendingRequest(method=method, on_error=on_error)
        self._send({"id": req_id, "method": method, "params": params})

    def answer_approval(self, handle: ProviderSession, approval_id: str, approve: bool) -> None:
        """Answer a server->client approval request."""
        pending = self._take_approval(handle, approval_id)
        if pending is None:
            raise RuntimeError("Yêu cầu duyệt không còn hiệu lực")
        self._send_approval_answer(pending.request, approve)

    def has_pending_approval(self, handle: ProviderSession) -> bool:
        with self._approvals_lock:
            return any(pending.owner is handle for pending in self._approvals.values())

    def _take_approval(self, handle: ProviderSession, approval_id: str) -> _ServerApproval | None:
        with self._approvals_lock:
            pending = self._approvals.get(approval_id)
            if pending is None or pending.owner is not handle:
                return None
            del self._approvals[approval_id]
            if handle.status == ProviderStatus.PENDING_APPROVAL and not any(
                other.owner is handle for other in self._approvals.values()
            ):
                handle.status = ProviderStatus.RUNNING
            return pending

    def _retire_approvals(self, handle: ProviderSession, turn_id: str = "") -> None:
        with self._approvals_lock:
            self._approvals = {
                approval_id: pending
                for approval_id, pending in self._approvals.items()
                if pending.owner is not handle or (turn_id and pending.turn_id not in ("", turn_id))
            }

    def _send_approval_answer(self, request: dict[str, Any], approve: bool) -> None:
        if APPROVAL_METHODS[request["method"]] == "permissions":
            # Grants exactly what was asked, for this turn only.
            grant = request["params"]["permissions"] if approve else {}
            result: dict[str, Any] = {"permissions": grant, "scope": "turn"}
        else:
            result = {"decision": "accept" if approve else "decline"}
        self._send({"id": request["id"], "result": result})

    # --- prompts ----------------------------------------------------------------

    def submit_prompt(self, session_id: str, prompt: str) -> None:
        with self._sessions_lock:
            entry = self._sessions.get(session_id)
            if entry is None:
                raise RuntimeError("codex app-server restarted — use /resume")
            entry.prompts.append(prompt)
            if entry.turn_active:
                return
            entry.turn_active = True
        try:
            self._start_next_turn(entry)
        except Exception:
            with self._sessions_lock:
                entry.prompts.clear()
                entry.turn_active = False
            raise

    def _start_next_turn(self, entry: _SessionEntry) -> None:
        with self._sessions_lock:
            if not entry.prompts:
                entry.turn_active = False
                return
            prompt = entry.prompts.popleft()
        words = prompt.split()
        if words and words[0] in ("/model", "/context"):
            self._run_local_command(entry, words)
            return
        entry.handle.status = ProviderStatus.RUNNING
        method = "turn/start"
        params: dict[str, Any] = {"threadId": entry.handle.provider_session_id}
        if words == ["/compact"]:
            method = "thread/compact/start"
        else:
            params["input"] = [{"type": "text", "text": prompt}]
            if entry.model:
                params["model"] = entry.model
        self.request_async(
            method, params, on_error=lambda message: self._turn_rejected(entry, message)
        )

    def _run_local_command(self, entry: _SessionEntry, words: list[str]) -> None:
        """/model and /context are answered here, in their turn in the queue."""
        session_id = entry.handle.session_id
        if words[0] == "/model" and len(words) > 1:
            entry.model = words[1]
            entry.handle.extra["model_override"] = words[1]
            text = f"Đã chọn model {words[1]}, áp dụng từ lượt sau"
        else:
            text = self.usage_line(session_id) or "Chưa có số liệu — gửi một prompt trước"
        entry.handle.status = ProviderStatus.IDLE
        self._invoke(entry, ProviderEvent(kind="text", text=text))
        self._invoke(entry, ProviderEvent(kind="result", text=text, is_result=True))
        self._start_next_turn(entry)

    def _turn_rejected(self, entry: _SessionEntry, message: str) -> None:
        """turn/start failed: no turn/completed will ever come for it."""
        entry.handle.status = ProviderStatus.ERROR
        entry.handle.last_error = message
        self._invoke(
            entry, ProviderEvent(kind="result", text=message, is_result=True, is_error=True)
        )
        self._start_next_turn(entry)

    # --- session registry ------------------------------------------------------

    def attach(self, session_id: str, handle: ProviderSession) -> None:
        with self._sessions_lock:
            self._sessions[session_id] = _SessionEntry(handle=handle)

    def detach(self, session_id: str) -> None:
        with self._sessions_lock:
            entry = self._sessions.pop(session_id, None)
        if entry is not None:
            self._retire_approvals(entry.handle)

    def set_models(self, session_id: str, chosen: str, default: str) -> None:
        with self._sessions_lock:
            entry = self._sessions.get(session_id)
            if entry is not None:
                entry.model = chosen
                entry.default_model = default

    def usage_line(self, session_id: str) -> str:
        with self._sessions_lock:
            entry = self._sessions.get(session_id)
        if entry is None:
            return ""
        parts = []
        if entry.model or entry.default_model:
            parts.append(f"model {entry.model or entry.default_model}")
        if entry.context_tokens:
            window = f" / {entry.context_window:,}" if entry.context_window else ""
            parts.append(f"ngữ cảnh {entry.context_tokens:,}{window} token")
        return " · ".join(parts)

    def set_callback(self, session_id: str, callback: EventCallback) -> None:
        with self._sessions_lock:
            entry = self._sessions.get(session_id)
            if entry is not None:
                entry.callback = callback

    # --- turn tracking ----------------------------------------------------------

    def set_current_turn(self, thread_id: str, turn_id: str) -> None:
        with self._turns_lock:
            self._turns[thread_id] = turn_id

    def clear_current_turn(self, thread_id: str) -> None:
        with self._turns_lock:
            self._turns.pop(thread_id, None)

    def current_turn_id(self, thread_id: str) -> str:
        with self._turns_lock:
            return self._turns.get(thread_id, "")

    # --- reader -----------------------------------------------------------------

    def _run(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        read1 = getattr(self._proc.stdout, "read1", None) or self._proc.stdout.read
        buf = b""
        try:
            while True:
                chunk = read1(65536)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    text = line.decode("utf-8", "replace").strip()
                    if not text:
                        continue
                    try:
                        msg = json.loads(text)
                    except json.JSONDecodeError:
                        continue
                    self._dispatch(msg)
        except Exception as exc:
            self.exit_reason = f"reader error: {exc}"
            logger.warning("codex reader error: %s", exc)
        finally:
            self.ready.clear()
            code: int | None = None
            with suppress(subprocess.TimeoutExpired):
                code = self._proc.wait(timeout=5)
            err = self._stderr.text() if self._stderr is not None else ""
            self.exit_reason = self.exit_reason or (
                f"codex app-server exited (code={code})" + (f": {err}" if err else "")
            )
            with self._pending_lock:
                for pending in self._pending.values():
                    pending.error = self.exit_reason
                    pending.response.set()
                self._pending.clear()
            self._fail_sessions()

    def _fail_sessions(self) -> None:
        """The process is gone: tell every session, or its prompts hang."""
        with self._sessions_lock:
            entries = list(self._sessions.values())
            for entry in entries:
                entry.prompts.clear()
                entry.turn_active = False
        with self._approvals_lock:
            self._approvals.clear()
        for entry in entries:
            entry.handle.status = ProviderStatus.ERROR
            entry.handle.last_error = self.exit_reason
            self._invoke(entry, ProviderEvent(kind="system", text=f"[provider] {self.exit_reason}"))

    def _dispatch(self, msg: dict[str, Any]) -> None:
        if "id" in msg and ("result" in msg or "error" in msg):
            self._handle_response(msg)
        elif "method" in msg and "id" in msg:
            self._handle_server_request(msg)
        elif "method" in msg:
            self._handle_notification(msg)

    def _handle_response(self, msg: dict[str, Any]) -> None:
        req_id = msg.get("id")
        if req_id is None:
            return
        with self._pending_lock:
            pending = self._pending.pop(req_id, None)
        if pending is None:
            return
        if "error" in msg:
            err = msg["error"] or {}
            pending.error = str(err.get("message") or err)
        else:
            pending.result = msg.get("result") or {}
            if pending.method == "initialize":
                self.ready.set()
        pending.response.set()
        if pending.error and pending.on_error is not None:
            pending.on_error(pending.error)

    def _handle_server_request(self, msg: dict[str, Any]) -> None:
        """Server asks us something (approvals). Wire to M11 via callback."""
        method = msg.get("method", "")
        req_id = msg["id"]
        params = msg.get("params") or {}
        if method not in APPROVAL_METHODS:
            # Unknown server request — empty result unblocks the server.
            self._send({"id": req_id, "result": {}})
            return
        thread_id = _nonblank_text(params.get("threadId")) if isinstance(params, dict) else ""
        entry = self._entry_for_thread(thread_id) if thread_id else None
        if entry is None:
            self._send_approval_answer(msg, False)
            return
        kind = APPROVAL_METHODS[method]
        key = (_nonblank_text(params.get("turnId")), _nonblank_text(params.get("itemId")))
        detail = _approval_description(kind, params, entry.approval_items.get(key, {}))
        if not detail or len(detail) > MAX_APPROVAL_DETAIL:
            self._send_approval_answer(msg, False)
            why = (
                f"dài hơn {MAX_APPROVAL_DETAIL} ký tự nên không hiện đủ để duyệt. "
                "Nhờ Codex chia nhỏ rồi làm lại."
                if detail
                else "thiếu chi tiết để duyệt."
            )
            self._invoke(entry, ProviderEvent(kind="tool", text=f"✗ Đã tự từ chối yêu cầu: {why}"))
            return
        handle = entry.handle
        with self._sessions_lock:
            active = self._sessions.get(handle.session_id) is entry
            if active:
                with self._approvals_lock:
                    self._approvals[str(req_id)] = _ServerApproval(handle, key[0], msg)
                    handle.status = ProviderStatus.PENDING_APPROVAL
        if not active:
            self._send_approval_answer(msg, False)
            return
        self._invoke(
            entry,
            ProviderEvent(
                kind="approval_request",
                text=detail,
                approval_id=str(req_id),
                approval_kind=kind,
                approval_payload={k: v for k, v in params.items()},
            ),
        )

    def _entry_for_thread(self, thread_id: str) -> _SessionEntry | None:
        with self._sessions_lock:
            for entry in self._sessions.values():
                if entry.handle.provider_session_id == thread_id:
                    return entry
        return None

    def _handle_notification(self, msg: dict[str, Any]) -> None:
        params = msg.get("params") or {}
        session_id = str(params.get("threadId") or "")
        with self._sessions_lock:
            entries = [
                entry
                for entry in self._sessions.values()
                if not session_id or entry.handle.provider_session_id == session_id
            ]
        for entry in entries:
            try:
                self._process_notification(entry, msg)
            except Exception:
                logger.exception("codex notification failed")

    def _process_notification(self, entry: _SessionEntry, msg: dict[str, Any]) -> None:
        handle = entry.handle
        method = msg.get("method", "")
        params = msg.get("params") or {}

        if method == "thread/status/changed":
            handle.status = self._map_thread_status(params.get("status"))
        elif method == "turn/started":
            handle.status = ProviderStatus.RUNNING
            turn = params.get("turn") or {}
            if turn.get("id") and handle.provider_session_id:
                self.set_current_turn(handle.provider_session_id, str(turn["id"]))
        elif method == "item/agentMessage/delta":
            # Text is taken once, from item/completed; deltas would duplicate it.
            handle.status = ProviderStatus.RUNNING
        elif method == "thread/tokenUsage/updated":
            usage = params.get("tokenUsage") or {}
            entry.context_tokens = int((usage.get("last") or {}).get("totalTokens") or 0)
            entry.context_window = int(usage.get("modelContextWindow") or 0)
        elif method == "item/started" and params.get("threadId") == handle.provider_session_id:
            item = params.get("item") or {}
            key = (_nonblank_text(params.get("turnId")), _nonblank_text(item.get("id")))
            if all(key) and item.get("type") == "fileChange":
                entry.approval_items[key] = {
                    "type": "fileChange",
                    "scope": _file_change_scope(item.get("changes")),
                }
            elif all(key) and item.get("type") == "commandExecution":
                entry.approval_items[key] = {
                    "type": "commandExecution",
                    "command": _nonblank_text(item.get("command")),
                    "cwd": _nonblank_text(item.get("cwd")),
                }
        elif method == "item/completed":
            item = params.get("item") or {}
            key = (_nonblank_text(params.get("turnId")), _nonblank_text(item.get("id")))
            entry.approval_items.pop(key, None)
            self._handle_item_completed(entry, item)
        elif (
            method == "serverRequest/resolved"
            and params.get("threadId") == handle.provider_session_id
        ):
            request_id = params.get("requestId")
            if request_id is not None and self._take_approval(handle, str(request_id)) is not None:
                self._invoke(
                    entry,
                    ProviderEvent(kind="approval_cancelled", text="", approval_id=str(request_id)),
                )
        elif method == "turn/completed":
            turn = params.get("turn") or {}
            turn_id = _nonblank_text(turn.get("id"))
            self._retire_approvals(handle, turn_id)
            entry.approval_items = {
                key: item
                for key, item in entry.approval_items.items()
                if turn_id and key[0] != turn_id
            }
            status = turn.get("status", "")
            is_error = status == "failed"
            text = ""
            err = turn.get("error")
            if isinstance(err, dict):
                text = str(err.get("message") or "")
            if status == "interrupted":
                text = text or "[turn interrupted]"
            if is_error:
                handle.status = ProviderStatus.ERROR
                handle.last_error = text or f"turn {status}"
            else:
                handle.status = ProviderStatus.IDLE
                handle.last_error = ""
            if handle.provider_session_id:
                self.clear_current_turn(handle.provider_session_id)
            self._invoke(
                entry,
                ProviderEvent(
                    kind="result",
                    text=text or f"[turn {status}]",
                    is_result=True,
                    is_error=is_error,
                    provider_session_id=handle.provider_session_id,
                ),
            )
            self._start_next_turn(entry)
        elif method == "error":
            err = params.get("error") or {}
            message = str(err.get("message") or "unknown error")
            # A fatal error is followed by turn/completed (failed), which ends
            # the turn; ending it here too would fail the next queued prompt.
            handle.last_error = message
            self._invoke(entry, ProviderEvent(kind="log", text=f"[codex error] {message}"))

    def _handle_item_completed(self, entry: _SessionEntry, item: dict[str, Any]) -> None:
        itype = item.get("type", "")
        if itype == "agentMessage":
            text = str(item.get("text") or "")
            if text:
                self._invoke(entry, ProviderEvent(kind="text", text=text))
        elif itype == "commandExecution":
            cmd = str(item.get("command") or "")
            status = item.get("status", "")
            exit_code = item.get("exitCode")
            output = str(item.get("aggregatedOutput") or "")
            line = f"[codex exec {status}] {cmd}"
            if exit_code is not None:
                line += f" (exit {exit_code})"
            if output:
                line += "\n" + output[-4000:]
            self._invoke(entry, ProviderEvent(kind="log", text=line))
            first, _, rest = cmd.partition("\n")
            done = f"▸ Lệnh: {first[:200]}" + (" …" if rest or len(first) > 200 else "")
            if status == "declined":
                done += " (bị từ chối)"
            elif exit_code:
                done += f" (exit {exit_code})"
            self._invoke(entry, ProviderEvent(kind="tool", text=done))
        elif itype == "fileChange":
            paths = [str(c.get("path")) for c in item.get("changes") or []]
            refused = " (bị từ chối)" if item.get("status") == "declined" else ""
            more = f" … (+{len(paths) - 10} file)" if len(paths) > 10 else ""
            text = f"▸ Sửa file: {', '.join(paths[:10])}{more}{refused}"
            self._invoke(entry, ProviderEvent(kind="tool", text=text))
        elif itype == "mcpToolCall":
            text = f"▸ {item.get('server')}.{item.get('tool')}"
            self._invoke(entry, ProviderEvent(kind="tool", text=text))
        elif itype == "webSearch":
            text = f"▸ Tìm web: {str(item.get('query') or '')[:200]}"
            self._invoke(entry, ProviderEvent(kind="tool", text=text))
        elif itype == "contextCompaction":
            self._invoke(entry, ProviderEvent(kind="tool", text="▸ Đã nén ngữ cảnh"))

    @staticmethod
    def _map_thread_status(status: Any) -> ProviderStatus:
        """thread/status/changed status object -> ProviderStatus."""
        if isinstance(status, dict):
            t = status.get("type", "")
            if t == "active":
                flags = status.get("activeFlags") or []
                if "waitingOnApproval" in flags:
                    return ProviderStatus.PENDING_APPROVAL
                return ProviderStatus.RUNNING
            if t == "systemError":
                return ProviderStatus.ERROR
            # idle / notLoaded -> no turn running
            return ProviderStatus.IDLE
        return ProviderStatus.RUNNING

    def _invoke(self, entry: _SessionEntry, event: ProviderEvent) -> None:
        if entry.callback is None:
            return
        try:
            entry.callback(entry.handle, event)
        except Exception:
            logger.exception("codex event callback failed")
