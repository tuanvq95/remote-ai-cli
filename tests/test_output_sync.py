"""Tests for Sprint 5 (M10): ANSI stripping, dedupe, retention purge,
incremental output retrieval (the server-side half the sidebar polls)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from remote_ai_cli.ansi import strip_ansi
from remote_ai_cli.config import (
    AgentConfig,
    AppConfig,
    ClaudeConfig,
    HostConfig,
    LoggingConfig,
    PollingConfig,
)
from remote_ai_cli.db import Database
from remote_ai_cli.repositories import EventRepository

# --- ANSI stripping -----------------------------------------------------------


def test_strip_plain_text_unchanged() -> None:
    assert strip_ansi("hello world\nline2") == "hello world\nline2"


def test_strip_color_codes() -> None:
    s = "\x1b[31mERROR\x1b[0m: something failed"
    assert strip_ansi(s) == "ERROR: something failed"


def test_strip_cursor_and_erase() -> None:
    s = "abc\x1b[2K\x1b[1;1Hdef"
    assert strip_ansi(s) == "abcdef"


def test_strip_osc_hyperlink() -> None:
    s = "text\x1b]8;;http://x\x07link\x1b]8;;\x07end"
    assert strip_ansi(s) == "textlinkend"


def test_strip_control_chars_keep_newline_tab() -> None:
    # \x08 (backspace) is stripped; \t and \n are kept.
    s = "a\x00b\x08c\td\ne\x0ff"
    assert strip_ansi(s) == "abc\td\nef"


def test_strip_empty() -> None:
    assert strip_ansi("") == ""


# --- duplicate event detection --------------------------------------------------


def test_duplicate_event_id_returns_existing_seq(tmp_path: Path) -> None:
    db = Database(tmp_path / "a.sqlite")
    repo = EventRepository(db)
    seq1 = repo.append("h1:1", "h1", "s1", "stdout", "first")
    seq2 = repo.append("h1:1", "h1", "s1", "stdout", "first")  # redelivery
    assert seq1 == seq2
    rows = db.query("SELECT * FROM events")
    assert len(rows) == 1


def test_unsynced_survives_api_failure(tmp_path: Path) -> None:
    """E2E: offline Sheets keeps events; they flush later in order."""

    class FlakySheets:
        def __init__(self) -> None:
            self.fail = True
            self.appended: list[list] = []

        def append_rows(self, sheet: str, rows: list, **kw: object) -> None:
            if self.fail:
                raise ConnectionError("offline")
            self.appended.extend(rows)

        def read_sheet(self, sheet: str) -> list[list[str]]:
            return []

        def batch_update(self, data: list[dict], **kw: object) -> None:
            pass

    from remote_ai_cli.agent_core import AgentCore

    cfg = AppConfig(
        host=HostConfig(id="h1"),
        polling=PollingConfig(),
        logging=LoggingConfig(),
        agent=AgentConfig(claude=ClaudeConfig()),
        spreadsheet_id="x",
        credentials_path="x",
    )
    db = Database(tmp_path / "a.sqlite")
    sheets = FlakySheets()

    class NoopReader:
        def fetch_pending(self) -> list:
            return []

    core = AgentCore(
        cfg=cfg,
        sheets=sheets,  # type: ignore[arg-type]
        db=db,
        command_reader=NoopReader(),  # type: ignore[arg-type]
        output=None,  # type: ignore[arg-type]
    )
    core.emit_event("s1", "stdout", "chunk-1")
    core.emit_event("s1", "stdout", "chunk-2")
    core.flush_output_once()  # fails, events stay unsynced
    assert len(core.event_repo.unsynced()) == 2

    sheets.fail = False
    core.flush_output_once()
    assert core.event_repo.unsynced() == []
    assert len(sheets.appended) == 2
    seqs = [r[1] for r in sheets.appended]
    assert seqs == sorted(seqs)  # order preserved (M10 acceptance)


# --- retention purge --------------------------------------------------------------


def _old_ts(days: int) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


def test_purge_removes_old_synced_events(tmp_path: Path) -> None:
    db = Database(tmp_path / "a.sqlite")
    repo = EventRepository(db)
    repo.append("e1", "h1", "s1", "stdout", "old1")
    repo.append("e2", "h1", "s1", "stdout", "old2")
    repo.mark_synced([1, 2])
    db.execute("UPDATE events SET ts = ?", (_old_ts(30),))
    repo.append("e3", "h1", "s1", "stdout", "fresh")
    repo.mark_synced([3])

    removed = repo.purge_older_than(days=7)
    assert removed == 2
    remaining = db.query("SELECT event_id FROM events ORDER BY seq")
    assert [r["event_id"] for r in remaining] == ["e3"]


def test_purge_keeps_unsynced(tmp_path: Path) -> None:
    db = Database(tmp_path / "a.sqlite")
    repo = EventRepository(db)
    repo.append("e1", "h1", "s1", "stdout", "old unsynced")
    db.execute("UPDATE events SET ts = ?", (_old_ts(30),))
    removed = repo.purge_older_than(days=7)
    assert removed == 0
    assert len(db.query("SELECT * FROM events")) == 1


def test_sheet_purge_clears_stale_rows(tmp_path: Path) -> None:
    """Agent-side: OUTPUT sheet rows older than retention get blanked."""
    from remote_ai_cli.agent_core import AgentCore

    cfg = AppConfig(
        host=HostConfig(id="h1"),
        polling=PollingConfig(),
        logging=LoggingConfig(),
        agent=AgentConfig(claude=ClaudeConfig(), output_retention_days=7),
        spreadsheet_id="x",
        credentials_path="x",
    )
    db = Database(tmp_path / "a.sqlite")

    class SheetSheets:
        def __init__(self) -> None:
            self.cleared: list[dict] = []

        def read_sheet(self, sheet: str) -> list[list[str]]:
            if sheet == "OUTPUT":
                header = [
                    "event_id",
                    "seq",
                    "host_id",
                    "session_id",
                    "stream",
                    "chunk",
                    "ts",
                    "synced",
                ]
                fresh_ts = datetime.now(UTC).isoformat()
                return [
                    header,
                    ["h1:1", "1", "h1", "s1", "stdout", "old", _old_ts(30), "TRUE"],
                    ["h1:2", "2", "h1", "s1", "stdout", "new", fresh_ts, "TRUE"],
                ]
            return []

        def append_rows(self, sheet: str, rows: list, **kw: object) -> None:
            pass

        def batch_update(self, data: list[dict], **kw: object) -> None:
            self.cleared.extend(data)

    class NoopReader:
        def fetch_pending(self) -> list:
            return []

    core = AgentCore(
        cfg=cfg,
        sheets=SheetSheets(),  # type: ignore[arg-type]
        db=db,
        command_reader=NoopReader(),  # type: ignore[arg-type]
        output=None,  # type: ignore[arg-type]
    )
    core.purge_old_events()
    sheets = core.sheets  # type: ignore[attr-defined]
    assert sheets.cleared, "expected stale OUTPUT row to be blanked"
    req = sheets.cleared[0]
    assert req["range"].startswith("OUTPUT!A2:")


def test_purge_rate_limited(tmp_path: Path) -> None:
    from remote_ai_cli.agent_core import AgentCore

    cfg = AppConfig(
        host=HostConfig(id="h1"),
        polling=PollingConfig(),
        logging=LoggingConfig(),
        agent=AgentConfig(claude=ClaudeConfig(), output_retention_days=7),
        spreadsheet_id="x",
        credentials_path="x",
    )
    db = Database(tmp_path / "a.sqlite")
    calls = {"n": 0}

    class CountingSheets:
        def read_sheet(self, sheet: str) -> list[list[str]]:
            calls["n"] += 1
            return []

        def append_rows(self, sheet: str, rows: list, **kw: object) -> None:
            pass

        def batch_update(self, data: list[dict], **kw: object) -> None:
            pass

    class NoopReader:
        def fetch_pending(self) -> list:
            return []

    core = AgentCore(
        cfg=cfg,
        sheets=CountingSheets(),  # type: ignore[arg-type]
        db=db,
        command_reader=NoopReader(),  # type: ignore[arg-type]
        output=None,  # type: ignore[arg-type]
    )
    core.purge_old_events()
    core.purge_old_events()
    assert calls["n"] == 1  # second call within 24h is skipped
