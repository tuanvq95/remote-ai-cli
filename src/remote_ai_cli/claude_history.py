"""What Claude Code keeps on this computer: its sessions and their token counts.

Read only, and only what the manager window shows: titles, folders, times and
token counts. Each session is a JSONL file under ~/.claude/projects/<folder>/,
with the files of its subagents in <session>/subagents/.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

MAX_TITLE_CHARS = 60


@dataclass(frozen=True)
class Reply:
    """Tokens of one answer of the model."""

    day: date
    fresh: int  # read for the first time
    output: int
    cached: int  # read again from the cache, much cheaper


@dataclass
class ClaudeSession:
    session_id: str
    cwd: str = ""
    title: str = ""
    last_used: float = 0.0
    # False when only files of its subagents are left: nothing to continue.
    resumable: bool = False
    replies: dict[str, Reply] = field(default_factory=dict)


@dataclass
class UsageRow:
    label: str
    replies: int = 0
    fresh: int = 0
    output: int = 0
    cached: int = 0


@dataclass
class _File:
    cwd: str = ""
    title: str = ""
    first_prompt: str = ""
    replies: dict[str, Reply] = field(default_factory=dict)


def history_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"


def open_sessions(folder: Path | None = None) -> set[str]:
    """Sessions open in a terminal or an editor right now. Only the ids are
    read; the .key files next to them are secrets of Claude Code."""
    found: set[str] = set()
    for path in (folder or history_dir().parent / "sessions").glob("*.json"):
        try:
            record = json.loads(path.read_bytes())
        except (OSError, ValueError):
            continue
        if isinstance(record, dict) and record.get("sessionId"):
            found.add(str(record["sessionId"]))
    return found


class ClaudeHistory:
    """Files are read again only when they changed."""

    def __init__(self, folder: Path | None = None) -> None:
        self.folder = folder or history_dir()
        self._cache: dict[Path, tuple[tuple[int, int], _File]] = {}

    def read(self) -> list[ClaudeSession]:
        """Most recently used first."""
        sessions: dict[str, ClaudeSession] = {}
        cache: dict[Path, tuple[tuple[int, int], _File]] = {}
        for path in sorted(self.folder.glob("*/**/*.jsonl")):
            parts = path.relative_to(self.folder).parts
            is_main = len(parts) == 2
            if not is_main and parts[2] != "subagents":
                continue
            try:
                stat = path.stat()
                version = (stat.st_mtime_ns, stat.st_size)
                cached = self._cache.get(path)
                content = cached[1] if cached and cached[0] == version else _read_file(path)
            except OSError:
                continue  # deleted or locked just now
            cache[path] = (version, content)
            session_id = path.stem if is_main else parts[1]
            session = sessions.setdefault(session_id, ClaudeSession(session_id))
            session.replies.update(content.replies)
            session.last_used = max(session.last_used, stat.st_mtime)
            if is_main:
                session.cwd = content.cwd or session.cwd
                session.title = content.title or content.first_prompt
                session.resumable = bool(content.replies)
            else:
                session.cwd = session.cwd or content.cwd
        self._cache = cache
        return sorted(sessions.values(), key=lambda s: s.last_used, reverse=True)


def _read_file(path: Path) -> _File:
    result = _File()
    with path.open("rb") as lines:
        for line in lines:
            # Most of a file is tool output: parse only the lines that matter.
            wanted = (
                b'"usage"' in line
                or b"-title" in line
                or not result.cwd
                or (not result.first_prompt and b'"user"' in line)
            )
            if not wanted:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue  # the last line may be half written
            if isinstance(record, dict):
                _add_record(result, record)
    return result


def _add_record(result: _File, record: dict[str, Any]) -> None:
    result.cwd = result.cwd or str(record.get("cwd") or "")
    kind = record.get("type")
    if kind == "ai-title":
        result.title = _short(str(record.get("aiTitle") or "")) or result.title
    message = record.get("message")
    if not isinstance(message, dict):
        return
    if kind == "user" and not result.first_prompt and not record.get("isMeta"):
        result.first_prompt = _short(_text(message.get("content")))
    usage = message.get("usage")
    if kind == "assistant" and isinstance(usage, dict):
        reply = Reply(
            day=_day(record.get("timestamp")),
            fresh=_count(usage, "input_tokens") + _count(usage, "cache_creation_input_tokens"),
            output=_count(usage, "output_tokens"),
            cached=_count(usage, "cache_read_input_tokens"),
        )
        # One answer is stored as several lines that repeat the same counts.
        # Messages written by the CLI itself have none.
        if reply.fresh or reply.output or reply.cached:
            result.replies[str(message.get("id") or record.get("uuid"))] = reply


def _count(usage: dict[str, Any], key: str) -> int:
    value = usage.get(key)
    return value if isinstance(value, int) else 0


def _day(timestamp: object) -> date:
    """The day on this computer's clock."""
    try:
        return datetime.fromisoformat(str(timestamp)).astimezone().date()
    except ValueError:
        return date.min


def _text(content: object) -> str:
    """What the user typed, without what the editor adds in <tags>."""
    blocks = content if isinstance(content, list) else [{"type": "text", "text": content}]
    for block in blocks:
        if isinstance(block, dict) and block.get("type") == "text":
            text = str(block.get("text") or "").strip()
            if text and not text.startswith("<"):
                return text
    return ""


def _short(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= MAX_TITLE_CHARS else line[: MAX_TITLE_CHARS - 1] + "…"


def usage_by(
    sessions: Iterable[ClaudeSession],
    label: Callable[[ClaudeSession, Reply], str],
    since: date | None = None,
) -> list[UsageRow]:
    """Totals per label, in the order the labels first appear."""
    rows: dict[str, UsageRow] = {}
    counted: set[str] = set()
    # Oldest first: a forked session repeats the answers of the one it came from.
    for session in sorted(sessions, key=lambda s: s.last_used):
        for reply_id, reply in session.replies.items():
            if reply_id in counted or (since is not None and reply.day < since):
                continue
            counted.add(reply_id)
            name = label(session, reply)
            row = rows.setdefault(name, UsageRow(name))
            row.replies += 1
            row.fresh += reply.fresh
            row.output += reply.output
            row.cached += reply.cached
    return list(rows.values())
