"""Tests for Sprint 5 (M10): ANSI stripping, dedupe, retention purge,
incremental output retrieval (the server-side half the sidebar polls)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from fakes import FakeTransport
from remote_ai_cli.agent_core import AgentCore
from remote_ai_cli.ansi import strip_ansi
from remote_ai_cli.config import (
    AgentConfig,
    AppConfig,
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


def make_core(tmp_path: Path) -> tuple[AgentCore, FakeTransport]:
    cfg = AppConfig(
        host=HostConfig(id="h1"),
        polling=PollingConfig(),
        logging=LoggingConfig(),
        agent=AgentConfig(output_retention_days=7),
    )
    transport = FakeTransport()
    return AgentCore(cfg=cfg, transport=transport, db=Database(tmp_path / "a.sqlite")), transport


def test_unsynced_survives_api_failure(tmp_path: Path) -> None:
    """E2E: offline keeps events; they flush later in order."""
    core, transport = make_core(tmp_path)
    core.emit_event("s1", "stdout", "chunk-1")
    core.emit_event("s1", "stdout", "chunk-2")
    transport.offline = True
    core.flush_output_once()  # fails, events stay unsynced
    assert len(core.event_repo.unsynced()) == 2

    transport.offline = False
    core.flush_output_once()
    assert core.event_repo.unsynced() == []
    assert [r[5] for r in transport.output[0]] == ["chunk-1", "chunk-2"]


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


def test_purge_rate_limited(tmp_path: Path) -> None:
    core, transport = make_core(tmp_path)
    core.purge_old_events()
    core.purge_old_events()
    assert transport.purges == 1  # second call within 24h is skipped
