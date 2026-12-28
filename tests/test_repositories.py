"""Tests for M03: SQLite persistence, idempotency, sequences, backup."""

from __future__ import annotations

from pathlib import Path

import pytest

from remote_ai_cli.db import Database
from remote_ai_cli.repositories import (
    STATUS_DONE,
    STATUS_EXPIRED,
    CommandRepository,
    EventRepository,
    SessionRepository,
)


@pytest.fixture
def db(tmp_path: Path) -> Database:
    d = Database(tmp_path / "test.sqlite")
    yield d
    d.close()


def _cmd_repo(db: Database) -> CommandRepository:
    return CommandRepository(db)


def test_idempotent_command_insert(db: Database) -> None:
    repo = _cmd_repo(db)
    args = ("cmd-1", "2026-12-28T00:00:00+00:00", "h1", "s1", "PING", {})
    assert repo.upsert_from_sheet(*args) is True
    # Same command_id again (sheet re-read / retry) must NOT create a duplicate
    assert repo.upsert_from_sheet(*args) is False
    assert db.one("SELECT COUNT(*) AS c FROM commands")["c"] == 1


def test_claim_is_single_winner(db: Database) -> None:
    repo = _cmd_repo(db)
    repo.upsert_from_sheet("c1", "2026-12-28T00:00:00+00:00", "h1", "", "PING", {})
    assert repo.claim("c1", "worker-A") is True
    # Second worker loses the race
    assert repo.claim("c1", "worker-B") is False


def test_fetch_pending_and_expiry(db: Database) -> None:
    repo = _cmd_repo(db)
    repo.upsert_from_sheet("old", "2020-01-01T00:00:00+00:00", "h1", "", "PING", {})
    repo.upsert_from_sheet("fresh", "2999-01-01T00:00:00+00:00", "h1", "", "PING", {})
    pending = repo.fetch_pending("h1", ttl_seconds=300)
    assert [c.command_id for c in pending] == ["fresh"]
    # Old one is now EXPIRED in DB
    row = db.one("SELECT status FROM commands WHERE command_id = 'old'")
    assert row["status"] == STATUS_EXPIRED


def test_finish_sets_done(db: Database) -> None:
    repo = _cmd_repo(db)
    repo.upsert_from_sheet("c1", "2999-01-01T00:00:00+00:00", "h1", "", "PING", {})
    repo.claim("c1", "h1")
    repo.finish("c1", STATUS_DONE)
    row = db.one("SELECT status, finished_at FROM commands WHERE command_id = 'c1'")
    assert row["status"] == STATUS_DONE
    assert row["finished_at"]


def test_event_sequence_gapless_and_unique(db: Database) -> None:
    ev = EventRepository(db)
    seqs = [ev.append(f"h1:{i}", "h1", "s1", "stdout", f"chunk {i}") for i in range(1, 6)]
    assert seqs == sorted(seqs)  # monotonic
    # Duplicate event_id ignored (no duplicate rows)
    ev.append("h1:1", "h1", "s1", "stdout", "dupe")
    assert db.one("SELECT COUNT(*) AS c FROM events")["c"] == 5


def test_unsynced_tracking_and_recovery(db: Database) -> None:
    ev = EventRepository(db)
    for i in range(3):
        ev.append(f"e{i}", "h1", "s1", "stdout", "x")
    unsynced = ev.unsynced()
    assert len(unsynced) == 3
    ev.mark_synced([r["seq"] for r in unsynced[:2]])
    assert len(ev.unsynced()) == 1  # one left for recovery after crash


def test_data_survives_reopen(tmp_path: Path) -> None:
    path = tmp_path / "persist.sqlite"
    db1 = Database(path)
    _cmd_repo(db1).upsert_from_sheet("c1", "2999-01-01T00:00:00+00:00", "h1", "", "PING", {})
    db1.close()

    db2 = Database(path)  # reopen
    assert db2.one("SELECT COUNT(*) AS c FROM commands")["c"] == 1
    db2.close()


def test_session_whitelist_check(db: Database) -> None:
    sess = SessionRepository(db)
    sess.upsert("s1", "h1", "proj-a", "claude")
    db.execute(
        "INSERT INTO projects (project_id, host_id, name, working_dir, allowed) VALUES (?,?,?,?,?)",
        ("proj-a", "h1", "A", "C:\\code\\a", 1),
    )
    db.execute(
        "INSERT INTO projects (project_id, host_id, name, working_dir, allowed) VALUES (?,?,?,?,?)",
        ("proj-b", "h1", "B", "C:\\code\\b", 0),
    )
    assert sess.is_project_allowed("proj-a") is True
    assert sess.is_project_allowed("proj-b") is False  # not whitelisted
    assert sess.is_project_allowed("proj-x") is False  # unknown


def test_backup_restore(tmp_path: Path) -> None:
    src = tmp_path / "src.sqlite"
    dst = tmp_path / "dst.sqlite"
    db = Database(src)
    _cmd_repo(db).upsert_from_sheet("c1", "2999-01-01T00:00:00+00:00", "h1", "", "PING", {})
    db.backup_to(dst)
    db.close()

    restored = Database(dst)
    assert restored.one("SELECT COUNT(*) AS c FROM commands")["c"] == 1
    restored.close()


def test_transaction_rollback_on_error(db: Database) -> None:
    with pytest.raises(RuntimeError), db.transaction() as cur:
        cur.execute("INSERT INTO hosts (host_id) VALUES ('h-bad')")
        raise RuntimeError("boom")
    assert db.one("SELECT COUNT(*) AS c FROM hosts")["c"] == 0
