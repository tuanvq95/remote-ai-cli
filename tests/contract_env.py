"""The real Apps Script sources wired to the real agent, for the contract tests.

Only the Google services (in tests/appsscript_bridge.mjs) and the AI CLI are
faked. Tests using this are skipped when Node is not installed.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from remote_ai_cli.agent_core import AgentCore
from remote_ai_cli.apps_script_client import AppsScriptClient, AppsScriptError
from remote_ai_cli.config import AgentConfig, AppConfig
from remote_ai_cli.db import Database
from remote_ai_cli.projects import ProjectRegistry
from remote_ai_cli.providers.base import ProviderEvent, ProviderSession, ProviderStatus
from remote_ai_cli.session_manager import SessionManager, attach_approval_recorder
from remote_ai_cli.transport_apps_script import AppsScriptTransport

NODE = shutil.which("node")

CONTENT, STATUS, REPLY, NOTE = 0, 1, 2, 3


class Bridge:
    def __init__(self) -> None:
        assert NODE is not None
        self.proc = subprocess.Popen(
            [NODE, str(Path(__file__).with_name("appsscript_bridge.mjs"))],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            encoding="utf-8",
        )

    def call(self, op: str, **args: Any) -> Any:
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write(json.dumps({"op": op, **args}) + "\n")
        self.proc.stdin.flush()
        reply = json.loads(self.proc.stdout.readline())
        assert "error" not in reply, reply["error"]
        return reply["ok"]

    def close(self) -> None:
        self.proc.terminate()
        self.proc.wait(timeout=10)


class BridgeClient(AppsScriptClient):
    def __init__(self, bridge: Bridge) -> None:
        super().__init__(url="bridge", token="unused", host_id="h1")
        self.bridge = bridge
        self.offline = False

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        if self.offline:
            raise AppsScriptError("offline")
        data: dict[str, Any] = self.bridge.call("post", body=body)
        assert data["success"], data
        return data


class FakeProvider:
    def __init__(self, name: str) -> None:
        self.name = name
        self.calls: list[tuple[str, ...]] = []
        self.handles: dict[str, ProviderSession] = {}
        self.callbacks: dict[str, Any] = {}

    def start(
        self, session_id: str, cwd: str, resume: str | None = None, mode: str = ""
    ) -> ProviderSession:
        self.calls.append(("start", session_id, mode))
        handle = ProviderSession(session_id=session_id, provider=self.name, cwd=cwd)
        handle.status = ProviderStatus.IDLE
        handle.provider_session_id = resume or f"p-{session_id}"
        self.handles[session_id] = handle
        return handle

    def on_event(self, session: ProviderSession, callback: Any) -> None:
        self.callbacks[session.session_id] = callback

    def send_prompt(self, session: ProviderSession, prompt: str) -> None:
        self.calls.append(("prompt", session.session_id, prompt))
        session.status = ProviderStatus.RUNNING

    def interrupt(self, session: ProviderSession) -> None:
        self.calls.append(("interrupt", session.session_id))

    def close(self, session: ProviderSession) -> None:
        self.calls.append(("close", session.session_id))
        session.status = ProviderStatus.CLOSED

    def resolve_approval(self, session: ProviderSession, approval_id: str, approve: bool) -> None:
        self.calls.append(("approval", approval_id, str(approve)))
        session.status = ProviderStatus.RUNNING

    # --- test drivers ---------------------------------------------------------

    def emit(self, session_id: str, event: ProviderEvent) -> None:
        self.callbacks[session_id](self.handles[session_id], event)

    def finish(self, session_id: str, text: str) -> None:
        self.emit(session_id, ProviderEvent(kind="text", text=text))
        self.handles[session_id].status = ProviderStatus.IDLE
        self.emit(session_id, ProviderEvent(kind="result", text=text, is_result=True))


class Env:
    def __init__(self, tmp_path: Path, bridge: Bridge, **agent: Any) -> None:
        cfg = AppConfig.model_validate(
            {
                "host": {"id": "h1"},
                "polling": {},
                "logging": {},
                "agent": AgentConfig(
                    projects=[{"project_id": "proj-a", "working_dir": str(tmp_path)}], **agent
                ),
            }
        )
        self.bridge = bridge
        self.db = Database(tmp_path / "agent.sqlite")
        ProjectRegistry(cfg, self.db).sync()
        self.client = BridgeClient(bridge)
        self.transport = AppsScriptTransport(self.client, "h1")
        self.core = AgentCore(cfg, self.transport, self.db)
        self.claude = FakeProvider("claude")
        self.manager = SessionManager(
            cfg, self.db, {"claude": self.claude}, on_event=self.core.emit_event
        )
        self.core.manager = self.manager
        attach_approval_recorder(self.manager, self.core.record_provider_approval)
        self.manager.on_turn_end = self.core.finish_turn

    def type(self, *lines: str) -> None:
        for line in lines:
            self.bridge.call("type", text=line)

    def tick(self) -> None:
        """One agent loop iteration: poll, run, ship output and state."""
        self.core.poll_once()
        self.core.resume_pending_approvals()
        self.core.flush_output_once()
        self.core._flush_transport()

    def view(self) -> dict[str, Any]:
        view: dict[str, Any] = self.bridge.call("view")
        return view

    def row(self, content: str) -> list[str]:
        for line in self.view()["history"]:
            if line[CONTENT] == content:
                return list(line)
        raise AssertionError(f"{content!r} not in {self.view()['history']}")

    # --- machine B's All-in-One tab -------------------------------------------

    def post_client(self, action: str, **body: Any) -> dict[str, Any]:
        reply: dict[str, Any] = self.bridge.call("client", body={"action": action, **body})
        return reply

    def client_view(self, session_id: str = "", since: Any = 0) -> dict[str, Any]:
        reply = self.post_client("view", session_id=session_id, since=since)
        assert reply["success"], reply
        return reply

    def client_submit(self, command_id: str, text: str, **body: Any) -> dict[str, Any]:
        """Send one line; `session_id` or `new_session` says where."""
        return self.post_client("submit", command_id=command_id, text=text, **body)

    def data(self) -> list[list[Any]]:
        rows: list[list[Any]] = self.bridge.call("data")
        return rows

    def open_session(self) -> str:
        return str(self.bridge.call("property", name="open_session"))

    def session_id(self, index: int = 0) -> str:
        rows = self.db.query("SELECT session_id FROM sessions ORDER BY rowid")
        return str(rows[index]["session_id"])
