"""How much of the Claude plan is used, and when it resets.

The CLI answers this itself, with the login it already has: no prompt is sent,
so asking costs nothing, and no credential is read here. `get_usage` is not a
documented request (seen working on 2.1.358), so anything unexpected is
reported as "not available" and never breaks the window.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from remote_ai_cli.providers.claude_provider import find_claude_exe
from remote_ai_cli.providers.process import stop_process

TIMEOUT_SECONDS = 30.0
WINDOWS = (("five_hour", "5 giờ"), ("seven_day", "Tuần"))
ARGUMENTS = [
    "-p",
    "--input-format",
    "stream-json",
    "--output-format",
    "stream-json",
    "--verbose",
    # Only a question: no session file, no MCP servers, no hooks of the user.
    "--no-session-persistence",
    "--strict-mcp-config",
    "--settings",
    '{"disableAllHooks":true}',
]
REQUEST = {
    "type": "control_request",
    "request_id": "limits",
    "request": {"subtype": "get_usage"},
}
NOT_READ = "Chưa đọc được hạn mức từ Claude. Sẽ tự thử lại."


class LimitsError(Exception):
    """Shown to the user as it is."""


@dataclass(frozen=True)
class Limit:
    label: str
    percent: float
    resets_at: datetime | None  # None: nothing used yet, so no period is running

    def to_json(self) -> dict[str, Any]:
        """As the Web App keeps it for the client."""
        return {
            "label": self.label,
            "percent": self.percent,
            "resets_at": self.resets_at.isoformat() if self.resets_at else "",
        }


def read_limits(exe: str = "", timeout: float = TIMEOUT_SECONDS) -> list[Limit]:
    try:
        process = subprocess.Popen(
            [exe or find_claude_exe(), *ARGUMENTS],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=tempfile.gettempdir(),  # not the agent's folder: it holds .env
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        raise LimitsError("Không tìm thấy Claude CLI trên máy này.") from exc
    try:
        output, _ = process.communicate((json.dumps(REQUEST) + "\n").encode(), timeout)
    except subprocess.TimeoutExpired as exc:
        stop_process(process)
        raise LimitsError(NOT_READ) from exc
    return parse_limits(output.decode("utf-8", "replace"))


def parse_limits(output: str) -> list[Limit]:
    answer = _answer(output)
    if answer.get("subtype") == "error":
        raise LimitsError("Bản Claude CLI này không cho biết hạn mức. Cập nhật Claude rồi thử lại.")
    body = answer.get("response") or {}
    if body.get("rate_limits_available") is False:
        raise LimitsError("Tài khoản Claude này không có hạn mức theo gói.")
    found = body.get("rate_limits") or {}
    try:
        limits = [
            Limit(
                label,
                float(found[key].get("utilization") or 0),
                datetime.fromisoformat(found[key]["resets_at"])
                if found[key].get("resets_at")
                else None,
            )
            for key, label in WINDOWS
            if found.get(key)
        ]
    except (AttributeError, TypeError, ValueError) as exc:
        raise LimitsError(NOT_READ) from exc
    if not limits:
        raise LimitsError(NOT_READ)
    return limits


def _answer(output: str) -> dict[str, Any]:
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "control_response":
            return dict(event.get("response") or {})
    return {}
