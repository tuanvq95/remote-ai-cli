"""What the manager window does, without the window (see manager_window).

It never talks to the Web App, and asks Claude only for the plan limits. The
agent does the rest, and takes its orders from the same SQLite file it keeps
everything else in.
"""

from __future__ import annotations

import subprocess
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from remote_ai_cli.agent_core import META_LAST_SYNC, META_READY
from remote_ai_cli.agent_lock import is_held
from remote_ai_cli.claude_history import (
    ClaudeHistory,
    ClaudeSession,
    Reply,
    UsageRow,
    open_sessions,
    usage_by,
)
from remote_ai_cli.claude_limits import Limit, read_limits
from remote_ai_cli.config import PROJECT_ROOT
from remote_ai_cli.db import Database
from remote_ai_cli.project_list import (
    add_projects,
    folder_problem,
    load_agent_section,
    new_project,
    remove_project,
    same_folder,
)
from remote_ai_cli.repositories import (
    LOCAL_PREFIX,
    SESSION_DELETED,
    STATUS_DONE,
    STATUS_FAILED,
    CommandRepository,
)

STOPPED, STARTING, RUNNING, OFFLINE = "stopped", "starting", "running", "offline"

TASK_NAME = "RAI-Agent"
# The slowest normal poll is 60 s, and one failed call may take 90 s.
OFFLINE_AFTER = timedelta(seconds=200)
# The watchdog starts a crashed agent again after 5 s.
RESTART_GAP_SECONDS = 12.0
# A provider may need its whole startup timeout, after a slow Web App call.
COMMAND_TIMEOUT_SECONDS = 120.0
# A session written to this recently is probably open somewhere.
RECENT_SECONDS = 600.0

EXISTING = "EXISTING"  # a Claude session the agent does not know yet
STATUS_LABELS = {
    "CREATING": "Đang mở",
    "IDLE": "Đang rảnh",
    "RUNNING": "Đang chạy",
    "PENDING_APPROVAL": "Chờ duyệt",
    "ERROR": "Bị ngắt",
    "CLOSED": "Đã đóng",
    EXISTING: "Có sẵn",
}
BUSY = ("RUNNING", "PENDING_APPROVAL")
LIVE = ("CREATING", "IDLE", *BUSY)

BY_DAY, BY_PROJECT, BY_SESSION = "Ngày", "Dự án", "Session"


class ManagerError(Exception):
    """Shown to the user as it is."""


@dataclass(frozen=True)
class AgentState:
    kind: str
    last_sync: datetime | None = None
    detail: str = ""


@dataclass(frozen=True)
class Project:
    project_id: str
    working_dir: str
    active: bool  # the running agent knows it


@dataclass(frozen=True)
class Session:
    session_id: str
    title: str
    project_id: str
    provider: str
    status: str
    last_used: datetime | None
    in_use: bool = False  # open outside the agent, as far as one can tell


class Manager:
    def __init__(
        self,
        root: Path = PROJECT_ROOT,
        history: ClaudeHistory | None = None,
        run_powershell: Callable[[list[str]], str] | None = None,
        open_elsewhere: Callable[[], set[str]] = open_sessions,
        ask_limits: Callable[[str], list[Limit]] = read_limits,
    ) -> None:
        self.root = root
        self.config_file = root / "config.yaml"
        self.lock_file = root / "data" / "agent.lock"
        self.log_file = root / "logs" / "agent.log"
        self.db = Database(root / "data" / "agent.sqlite")
        self.commands = CommandRepository(self.db)
        self.history = history or ClaudeHistory()
        self._powershell = run_powershell or _powershell
        self._open_elsewhere = open_elsewhere
        self._read_limits = ask_limits
        self._last_held = float("-inf")

    # --- the agent ---------------------------------------------------------------

    def state(self) -> AgentState:
        last_sync = _time(self.db.get_meta(META_LAST_SYNC))
        if not is_held(self.lock_file):
            if time.monotonic() - self._last_held < RESTART_GAP_SECONDS:
                return AgentState(STARTING, last_sync, self._last_error())
            return AgentState(STOPPED, last_sync)
        self._last_held = time.monotonic()
        ready = _time(self.db.get_meta(META_READY))
        if ready is None:
            return AgentState(STARTING, last_sync, self._last_error())
        # The first poll comes a moment after it is ready.
        if datetime.now(UTC) - max(ready, last_sync or ready) > OFFLINE_AFTER:
            return AgentState(OFFLINE, last_sync)
        return AgentState(RUNNING, last_sync)

    def _last_error(self) -> str:
        """The last log line, when it says what went wrong."""
        try:
            with self.log_file.open("rb") as log:
                log.seek(max(0, self.log_file.stat().st_size - 4000))
                lines = log.read().decode("utf-8", "replace").splitlines()
        except OSError:
            return ""
        last = lines[-1] if lines else ""
        return last.split(" ERROR ", 1)[1].strip() if " ERROR " in last else ""

    def start(self) -> None:
        """Also the way to restart: whatever is left of the last run is stopped."""
        self.stop()
        self._powershell(
            ["-Command", f"Start-ScheduledTask -TaskName {TASK_NAME} -ErrorAction Stop"]
        )
        self._last_held = time.monotonic()  # "starting" until it holds the lock

    def stop(self) -> None:
        self._powershell(["-File", str(self.root / "scripts" / "stop-agent.ps1")])
        deadline = time.monotonic() + 10
        while is_held(self.lock_file):
            if time.monotonic() > deadline:
                raise ManagerError("Chưa tắt được agent. Thử lại sau vài giây.")
            time.sleep(0.2)
        self._last_held = float("-inf")

    # --- projects ----------------------------------------------------------------

    def _agent_config(self) -> dict[str, Any]:
        try:
            return load_agent_section(self.config_file)
        except Exception as exc:
            raise ManagerError(f"Không đọc được config.yaml: {exc}") from exc

    def _configured(self) -> list[dict[str, Any]]:
        return list(self._agent_config().get("projects") or [])

    def _allowed(self) -> dict[str, str]:
        rows = self.db.query("SELECT project_id, working_dir FROM projects WHERE allowed = 1")
        return {str(r["project_id"]): str(r["working_dir"]) for r in rows}

    def projects(self) -> list[Project]:
        allowed = self._allowed()
        # An id written twice by hand: the last one counts, as for the agent.
        configured = {str(p["project_id"]): str(p["working_dir"]) for p in self._configured()}
        return [
            Project(project_id, folder, active=allowed.get(project_id) == folder)
            for project_id, folder in configured.items()
        ]

    def needs_restart(self) -> bool:
        """The agent reads the project list only when it starts."""
        configured = {str(p["project_id"]): str(p["working_dir"]) for p in self._configured()}
        return configured != self._allowed()

    def add_project(self, folder: str) -> str:
        config = self._agent_config()
        known = list(config.get("projects") or [])
        problem = folder_problem(folder, known, list(config.get("project_root_dirs") or []))
        if problem:
            raise ManagerError(problem)
        project = new_project(folder, known)
        add_projects(self.config_file, [project])
        return project["project_id"]

    def remove_project(self, project_id: str) -> None:
        remove_project(self.config_file, project_id)

    # --- sessions ----------------------------------------------------------------

    def busy_sessions(self) -> int:
        row = self.db.one(
            "SELECT COUNT(*) AS n FROM sessions WHERE status IN (?, ?)",
            BUSY,
        )
        return int(row["n"]) if row else 0

    def sessions(self) -> list[Session]:
        """The agent's own, live ones first, then those Claude keeps on this
        computer for the configured projects."""
        rows = self.db.query(
            "SELECT * FROM sessions WHERE status != ? ORDER BY updated_at DESC", (SESSION_DELETED,)
        )
        own = [
            Session(
                session_id=str(r["session_id"]),
                title=str(r["title"]) or str(r["session_id"])[:8],
                project_id=str(r["project_id"]),
                provider=str(r["provider"]),
                status=str(r["status"]),
                last_used=_time(str(r["updated_at"])),
            )
            for r in rows
        ]
        own.sort(key=lambda s: s.status not in LIVE)
        known = {str(r["provider_session_id"]) for r in rows if r["provider_session_id"]}
        projects = self.projects()
        elsewhere = self._open_elsewhere()
        existing = []
        for found in self.history.read():
            project = _project_of(found, projects)
            if project is None or not found.resumable or found.session_id in known:
                continue
            existing.append(
                Session(
                    session_id=found.session_id,
                    title=found.title or found.session_id[:8],
                    project_id=project.project_id,
                    provider="claude",
                    status=EXISTING,
                    last_used=datetime.fromtimestamp(found.last_used, UTC),
                    in_use=found.session_id in elsewhere
                    or time.time() - found.last_used < RECENT_SECONDS,
                )
            )
        return own + existing

    def new_session(self, project_id: str, provider: str, title: str) -> None:
        self._control("/new", "", project_id=project_id, provider=provider, title=title)

    def interrupt(self, session: Session) -> None:
        self._control("/stop", session.session_id)

    def close_session(self, session: Session) -> None:
        self._control("/end", session.session_id)

    def continue_session(self, session: Session) -> None:
        if session.status != EXISTING:
            self._control("/resume", session.session_id)
            return
        self._send(
            "ADOPT_SESSION",
            "",
            {
                "project_id": session.project_id,
                "provider": session.provider,
                "provider_session_id": session.session_id,
                "title": session.title,
            },
        )

    def _control(self, name: str, session_id: str, **fields: str) -> None:
        args = [fields["project_id"], fields["provider"]] if name == "/new" else []
        self._send("CONTROL", session_id, {"name": name, "args": args, **fields})

    def _send(self, action: str, session_id: str, payload: dict[str, Any]) -> None:
        """Hand one command to the agent and wait for its answer."""
        if self.state().kind not in (RUNNING, OFFLINE):
            raise ManagerError("Agent chưa chạy. Bấm Bật rồi thử lại.")
        host = self.db.one("SELECT host_id FROM hosts ORDER BY last_heartbeat DESC LIMIT 1")
        command_id = str(uuid.uuid4())
        self.commands.add_local(
            command_id, str(host["host_id"]) if host else "", session_id, action, payload
        )
        command_id = LOCAL_PREFIX + command_id
        deadline = time.monotonic() + COMMAND_TIMEOUT_SECONDS
        while True:
            row = self.db.one("SELECT * FROM commands WHERE command_id = ?", (command_id,))
            if row is not None and row["status"] == STATUS_DONE:
                return
            if row is not None and row["status"] == STATUS_FAILED:
                raise ManagerError(str(row["error"]) or "Agent không thực hiện được")
            if time.monotonic() > deadline or not is_held(self.lock_file):
                if self.commands.cancel(command_id, "Agent không trả lời"):
                    raise ManagerError("Agent không trả lời. Lệnh đã được hủy.")
                raise ManagerError("Agent nhận lệnh nhưng chưa báo kết quả. Xem lại danh sách.")
            time.sleep(0.3)

    # --- usage -------------------------------------------------------------------

    def limits(self) -> list[Limit]:
        """Plan limits of Claude. Starts the CLI, so it takes a second or two."""
        claude = self._agent_config().get("claude") or {}
        return self._read_limits(str(claude.get("exe") or ""))

    def usage(self, by: str, days: int | None) -> list[UsageRow]:
        """Every Claude session on this computer; `days` counts today."""
        projects = self.projects()

        def project_name(session: ClaudeSession, _: Reply) -> str:
            project = _project_of(session, projects)
            return project.project_id if project else session.cwd or "(không rõ)"

        def session_name(session: ClaudeSession, _: Reply) -> str:
            return f"{session.title or '(không tên)'}  ·  {session.session_id[:8]}"

        def day(_: ClaudeSession, reply: Reply) -> str:
            return reply.day.isoformat()

        since = date.today() - timedelta(days=days - 1) if days else None
        label = {BY_DAY: day, BY_PROJECT: project_name, BY_SESSION: session_name}[by]
        rows = usage_by(self.history.read(), label, since)
        if by == BY_DAY:
            return sorted(rows, key=lambda r: r.label, reverse=True)
        return sorted(rows, key=lambda r: r.output, reverse=True)


def _project_of(session: ClaudeSession, projects: list[Project]) -> Project | None:
    """Claude continues a session only from the folder it was started in."""
    if not session.cwd:
        return None
    return next((p for p in projects if same_folder(session.cwd, p.working_dir)), None)


def _time(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _powershell(arguments: list[str]) -> str:
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", *arguments],
        capture_output=True,
        text=True,
        errors="replace",
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=60,
        check=False,
    )
    if result.returncode != 0:
        if TASK_NAME in " ".join(arguments):
            raise ManagerError("Chưa bật được agent. Bấm đúp setup.cmd để cài đặt trước.")
        raise ManagerError(result.stderr.strip() or "PowerShell báo lỗi")
    return result.stdout
