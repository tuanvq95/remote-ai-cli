"""S1 regression tests: B4/B9/B10 and the config-level project whitelist.

Each test reproduces the bug it fixes (fail before the fix, pass after).
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from remote_ai_cli.config import (
    AgentConfig,
    AppConfig,
    HostConfig,
    LoggingConfig,
    PollingConfig,
    ProjectConfig,
)
from remote_ai_cli.db import Database
from remote_ai_cli.paths import path_under_root
from remote_ai_cli.projects import ProjectRegistry
from remote_ai_cli.repositories import SessionRepository

# --- B1: config is the authoritative project source ----------------------------


def _cfg(projects: list[ProjectConfig] | None = None) -> AppConfig:
    return AppConfig(
        host=HostConfig(id="h1", name="t"),
        polling=PollingConfig(),
        logging=LoggingConfig(),
        agent=AgentConfig(projects=projects or []),
        spreadsheet_id="x",
        credentials_path="x",
    )


def test_registry_syncs_from_config(tmp_path: Path) -> None:
    """B1: projects declared in config land in SQLite automatically."""
    db = Database(tmp_path / "a.sqlite")
    cfg = _cfg([ProjectConfig(project_id="proj-a", working_dir="C:\\code\\a")])
    ProjectRegistry(cfg, db).sync()
    assert SessionRepository(db).is_project_allowed("proj-a") is True


def test_registry_revokes_removed_projects(tmp_path: Path) -> None:
    db = Database(tmp_path / "a.sqlite")
    cfg = _cfg([ProjectConfig(project_id="proj-a", working_dir="C:\\code\\a")])
    ProjectRegistry(cfg, db).sync()
    # Project removed from config: row stays (history) but is no longer allowed.
    cfg2 = _cfg([])
    ProjectRegistry(cfg2, db).sync()
    assert SessionRepository(db).is_project_allowed("proj-a") is False


def test_config_rejects_relative_working_dir() -> None:
    """S1-3: empty/relative dirs used to pass silently (B6 root cause)."""
    with pytest.raises(ValueError, match="absolute"):
        AgentConfig(projects=[ProjectConfig(project_id="p", working_dir="relative/dir")])


# --- B6: directory-aware containment --------------------------------------------


def test_path_under_root_directory_aware() -> None:
    assert path_under_root("C:\\work\\proj", "C:\\work") is True
    assert path_under_root("C:\\work", "C:\\work") is True
    assert path_under_root("C:\\work-secret", "C:\\work") is False
    assert path_under_root("C:\\elsewhere", "C:\\work") is False


# --- B9: dead sessions free their slot ------------------------------------------


def test_error_session_does_not_consume_limit(tmp_path: Path) -> None:
    db = Database(tmp_path / "a.sqlite")
    sess = SessionRepository(db)
    sess.upsert("s1", "h1", "p", "claude", status="ERROR")
    sess.upsert("s2", "h1", "p", "claude", status="CLOSED")
    sess.upsert("s3", "h1", "p", "claude", status="IDLE")
    assert sess.count_live("h1") == 1


# --- B10: SQLite is thread-safe under concurrent use ------------------------------


def test_database_lock_survives_concurrent_writers(tmp_path: Path) -> None:
    db = Database(tmp_path / "a.sqlite")
    errors: list[BaseException] = []

    def writer(n: int) -> None:
        try:
            for i in range(50):
                db.execute(
                    "INSERT OR REPLACE INTO hosts (host_id, name) VALUES (?, ?)",
                    (f"h{n}", f"writer-{i}"),
                )
                db.query("SELECT * FROM hosts")
        except BaseException as exc:  # pragma: no cover - failure path
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert errors == []
    assert db.one("SELECT COUNT(*) AS c FROM hosts")["c"] >= 4


# --- B4: approvals never block the loop ------------------------------------------


def test_approval_wait_does_not_block_poll(tmp_path: Path) -> None:
    """The old design blocked poll_once until a decision arrived; the park
    model must return promptly and keep the loop usable."""
    from remote_ai_cli.agent_core import STATUS_WAITING_APPROVAL, AgentCore
    from remote_ai_cli.command_reader import Command
    from remote_ai_cli.transport import SheetsAPIAdapter

    class FakeSheets:
        def read_sheet(self, sheet: str) -> list[list[str]]:
            return []

        def append_rows(self, sheet: str, rows: list, **kw: object) -> None:
            pass

        def batch_update(self, data: list[dict], **kw: object) -> None:
            pass

    class FakeReader:
        def __init__(self, commands: list[Command]) -> None:
            self.commands = commands

        def fetch_pending(self) -> list[Command]:
            return self.commands

    db = Database(tmp_path / "a.sqlite")
    cfg = AppConfig(
        host=HostConfig(id="h1", name="t"),
        polling=PollingConfig(),
        logging=LoggingConfig(),
        agent=AgentConfig(command_ttl_seconds=300, approve_actions=["SEND_PROMPT"]),
        spreadsheet_id="x",
        credentials_path="x",
    )
    cmd = Command(
        command_id="c1",
        created_at="2999-01-01T00:00:00+00:00",
        host_id="h1",
        session_id="",
        action="SEND_PROMPT",
        payload={"prompt": "x"},
        row_index=2,
    )
    core = AgentCore(cfg=cfg, transport=SheetsAPIAdapter(FakeReader([cmd]), FakeSheets()), db=db)
    started = time.monotonic()
    assert core.poll_once() == 0  # parked
    elapsed = time.monotonic() - started
    assert elapsed < 5, "poll_once blocked on the approval"
    row = db.one("SELECT status FROM commands WHERE command_id='c1'")
    assert row["status"] == STATUS_WAITING_APPROVAL
    # The loop still works while parked: heartbeat + flush must not error.
    core.register_host()
    core.flush_output_once()
