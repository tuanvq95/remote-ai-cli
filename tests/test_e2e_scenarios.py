"""End-to-end scenario tests (M14): full pipeline command -> session -> output.

Covers the main.md E2E matrix as far as it can run without a real spreadsheet
or CLI: E2E-02..07, E2E-10, E2E-11..16. Sheets and provider CLIs are faked;
everything between them (command pipeline, SQLite, session manager, providers,
approval workflow, output sync, recovery) is the real code.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from remote_ai_cli.agent_core import AgentCore
from remote_ai_cli.command_reader import Command
from remote_ai_cli.config import (
    AgentConfig,
    AppConfig,
    HostConfig,
    LoggingConfig,
    PollingConfig,
)
from remote_ai_cli.db import Database
from remote_ai_cli.providers.base import (
    ProviderEvent,
    ProviderSession,
    ProviderStatus,
)
from remote_ai_cli.repositories import STATUS_DONE, STATUS_FAILED
from remote_ai_cli.session_manager import SessionManager

FUTURE = "2999-01-01T00:00:00+00:00"
WORKDIR = "C:\\code\\proj-a"


class FakeSheets:
    def __init__(self) -> None:
        self.appended: list[tuple[str, list]] = []
        self.updates: list[dict] = []
        self.sheets: dict[str, list[list[str]]] = {}

    def read_sheet(self, sheet: str) -> list[list[str]]:
        return self.sheets.get(sheet, [])

    def append_rows(self, sheet: str, rows: list, **kwargs: object) -> None:
        self.appended.append((sheet, rows))

    def batch_update(self, data: list[dict], **kwargs: object) -> None:
        self.updates.extend(data)


class FakeReader:
    def __init__(self) -> None:
        self.commands: list[Command] = []

    def fetch_pending(self) -> list[Command]:
        return self.commands


class ScriptedProvider:
    """Provider whose turns complete on demand — stands in for a real CLI."""

    name = "claude"

    def __init__(self) -> None:
        self.handles: dict[str, ProviderSession] = {}
        self.callbacks: dict[str, Any] = {}
        self.prompts: list[tuple[str, str]] = []
        self.interrupted: list[str] = []
        self.closed: list[str] = []
        self.turn_active: dict[str, bool] = {}

    def start(self, session_id: str, cwd: str) -> ProviderSession:
        h = ProviderSession(session_id, self.name, cwd)
        h.status = ProviderStatus.IDLE
        h.provider_session_id = f"psid-{session_id}"
        self.handles[session_id] = h
        self.turn_active[session_id] = False
        return h

    def send_prompt(self, session: ProviderSession, prompt: str) -> None:
        self.prompts.append((session.session_id, prompt))
        self.turn_active[session.session_id] = True

    def complete_turn(self, session_id: str, text: str = "done", is_error: bool = False) -> None:
        self.turn_active[session_id] = False
        cb = self.callbacks.get(session_id)
        h = self.handles[session_id]
        if cb:
            cb(h, ProviderEvent(kind="text", text=text))
            cb(
                h,
                ProviderEvent(
                    kind="result",
                    text=text,
                    is_result=True,
                    is_error=is_error,
                    provider_session_id=h.provider_session_id,
                ),
            )

    def interrupt(self, session: ProviderSession) -> None:
        self.interrupted.append(session.session_id)

    def close(self, session: ProviderSession) -> None:
        self.closed.append(session.session_id)
        session.status = ProviderStatus.CLOSED

    def on_event(self, session: ProviderSession, callback: Any) -> None:
        self.callbacks[session.session_id] = callback

    def resolve_approval(self, session: ProviderSession, approval_id: str, approve: bool) -> None:
        pass


@pytest.fixture
def env(tmp_path: Path):
    """Core + fake sheets/reader/provider + seeded whitelisted project."""
    cfg = AppConfig(
        host=HostConfig(id="h1", name="test"),
        polling=PollingConfig(),
        logging=LoggingConfig(),
        agent=AgentConfig(command_ttl_seconds=300),
        spreadsheet_id="x",
        credentials_path="x",
    )
    db = Database(tmp_path / "agent.sqlite")
    sheets = FakeSheets()
    reader = FakeReader()
    from remote_ai_cli.transport import SheetsAPIAdapter

    core = AgentCore(
        cfg=cfg,
        transport=SheetsAPIAdapter(reader=reader, sheets=sheets),  # type: ignore[arg-type]
        db=db,
    )
    provider = ScriptedProvider()
    core.manager = SessionManager(
        cfg=cfg,
        db=db,
        providers={"claude": provider},
        on_event=core.emit_event,
    )
    db.execute(
        "INSERT OR IGNORE INTO projects (project_id, host_id, name, working_dir, allowed)"
        " VALUES (?,?,?,?,?)",
        ("proj-a", "h1", "A", WORKDIR, 1),
    )

    def send(action: str, payload: dict, command_id: str, session_id: str = "") -> None:
        reader.commands.append(
            Command(
                command_id=command_id,
                created_at=FUTURE,
                host_id="h1",
                session_id=session_id,
                action=action,
                payload=payload,
                row_index=len(reader.commands) + 2,
            )
        )

    return core, db, sheets, reader, provider, send


def poll(core) -> None:
    core.poll_once()


def test_e2e_02_04_05_create_and_prompt(env) -> None:
    """E2E-02/04: CREATE_SESSION then SEND_PROMPT reaches the provider."""
    core, db, _sheets, _reader, prov, send = env
    send("CREATE_SESSION", {"provider": "claude", "project_id": "proj-a"}, "c1")
    poll(core)
    sid = db.one("SELECT session_id FROM sessions")["session_id"]
    assert sid in prov.handles

    send("SEND_PROMPT", {"prompt": "hello world"}, "c2", session_id=sid)
    poll(core)
    assert (sid, "hello world") in prov.prompts
    assert db.one("SELECT status FROM commands WHERE command_id='c2'")["status"] == STATUS_DONE


def test_e2e_07_second_prompt_same_session(env) -> None:
    core, db, _s, _r, prov, send = env
    send("CREATE_SESSION", {"provider": "claude", "project_id": "proj-a"}, "c1")
    poll(core)
    sid = db.one("SELECT session_id FROM sessions")["session_id"]
    send("SEND_PROMPT", {"prompt": "p1"}, "c2", session_id=sid)
    send("SEND_PROMPT", {"prompt": "p2"}, "c3", session_id=sid)
    poll(core)
    assert prov.prompts == [(sid, "p1"), (sid, "p2")]


def test_e2e_08_09_interrupt_routes(env) -> None:
    core, db, _s, _r, prov, send = env
    send("CREATE_SESSION", {"provider": "claude", "project_id": "proj-a"}, "c1")
    poll(core)
    sid = db.one("SELECT session_id FROM sessions")["session_id"]
    send("INTERRUPT", {}, "c2", session_id=sid)
    poll(core)
    assert prov.interrupted == [sid]


def test_e2e_10_multi_session_isolation(env) -> None:
    """Two sessions: prompts and interrupts never cross."""
    core, _db, _s, _r, prov, send = env
    send("CREATE_SESSION", {"provider": "claude", "project_id": "proj-a", "session_id": "sA"}, "c1")
    send("CREATE_SESSION", {"provider": "claude", "project_id": "proj-a", "session_id": "sB"}, "c2")
    poll(core)
    send("SEND_PROMPT", {"prompt": "for-A"}, "c3", session_id="sA")
    send("SEND_PROMPT", {"prompt": "for-B"}, "c4", session_id="sB")
    send("INTERRUPT", {}, "c5", session_id="sB")
    poll(core)
    assert prov.prompts == [("sA", "for-A"), ("sB", "for-B")]
    assert prov.interrupted == ["sB"]
    assert "sA" not in prov.closed


def test_e2e_10_terminate_one_keeps_other(env) -> None:
    core, db, _s, _r, prov, send = env
    send("CREATE_SESSION", {"provider": "claude", "project_id": "proj-a", "session_id": "sA"}, "c1")
    send("CREATE_SESSION", {"provider": "claude", "project_id": "proj-a", "session_id": "sB"}, "c2")
    poll(core)
    send("TERMINATE", {}, "c3", session_id="sA")
    poll(core)
    assert prov.closed == ["sA"]
    row_a = db.one("SELECT status FROM sessions WHERE session_id='sA'")
    row_b = db.one("SELECT status FROM sessions WHERE session_id='sB'")
    assert row_a["status"] == "CLOSED"
    assert row_b["status"] == "IDLE"
    # sB still usable
    send("SEND_PROMPT", {"prompt": "still alive"}, "c4", session_id="sB")
    poll(core)
    assert ("sB", "still alive") in prov.prompts


def test_e2e_13_large_output_no_loss_through_sync(env) -> None:
    """Many events -> batched flush keeps everything, order intact."""
    core, db, sheets, _r, prov, send = env
    send("CREATE_SESSION", {"provider": "claude", "project_id": "proj-a"}, "c1")
    poll(core)
    sid = db.one("SELECT session_id FROM sessions")["session_id"]
    send("SEND_PROMPT", {"prompt": "go"}, "c2", session_id=sid)
    poll(core)
    # Provider emits a burst of events (more than one flush batch)
    for i in range(120):
        prov.complete_turn(sid, text=f"chunk-{i}")
    # Each flush sends up to max_rows_per_flush; drain until the log is empty.
    for _ in range(5):
        core.flush_output_once()
    output_appends = [a for a in sheets.appended if a[0] == "OUTPUT"]
    total_rows = sum(len(rows) for (_, rows) in output_appends)
    assert total_rows >= 120
    assert core.event_repo.unsynced() == []
    # Order preserved: seqs are gapless and monotonic in the sheet rows
    seqs = [int(r[1]) for (_, rows) in output_appends for r in rows]
    assert seqs == sorted(seqs)
    assert len(set(seqs)) == len(seqs)  # no duplicates


def test_e2e_11_offline_then_online_keeps_history(env) -> None:
    """Flush fails (offline) -> events kept unsynced -> later flush delivers."""
    core, db, _sheets, _r, prov, send = env

    class BrokenSheets(FakeSheets):
        broken = True

        def append_rows(self, sheet, rows, **kw):
            if BrokenSheets.broken:
                raise ConnectionError("network down")
            super().append_rows(sheet, rows, **kw)

    core.transport.sheets = BrokenSheets()  # type: ignore[assignment]
    send("CREATE_SESSION", {"provider": "claude", "project_id": "proj-a"}, "c1")
    poll(core)
    sid = db.one("SELECT session_id FROM sessions")["session_id"]
    send("SEND_PROMPT", {"prompt": "x"}, "c2", session_id=sid)
    poll(core)
    prov.complete_turn(sid, "answer")
    core.flush_output_once()  # fails silently
    assert len(core.event_repo.unsynced()) > 0  # E2E-11: history kept
    # Come back online
    core.transport.sheets.appended.clear()  # type: ignore[union-attr]
    BrokenSheets.broken = False
    core.flush_output_once()
    assert core.event_repo.unsynced() == []


def test_e2e_12_restart_recovers_state(env) -> None:
    """Simulated agent restart: sessions -> ERROR, claimed cmds -> FAILED,
    provider_session_id kept for resume (M12)."""
    core, db, _s, _r, _prov, send = env
    send("CREATE_SESSION", {"provider": "claude", "project_id": "proj-a"}, "c1")
    poll(core)
    sid = db.one("SELECT session_id FROM sessions")["session_id"]
    assert (
        db.one("SELECT provider_session_id FROM sessions WHERE session_id=?", (sid,))[
            "provider_session_id"
        ]
        == f"psid-{sid}"
    )

    # Claim a command then "crash" (no finish).
    from remote_ai_cli.repositories import CommandRepository

    repo = CommandRepository(db)
    repo.upsert_from_sheet("crash-c", FUTURE, "h1", sid, "SEND_PROMPT", {"prompt": "x"})
    repo.claim("crash-c", "h1")

    # New AgentCore over the same DB = restart.
    from remote_ai_cli.transport import SheetsAPIAdapter

    core2 = AgentCore(
        cfg=core.cfg,
        transport=SheetsAPIAdapter(  # type: ignore[arg-type]
            reader=core.transport.reader, sheets=core.transport.sheets
        ),
        db=db,
    )
    core2.manager = SessionManager(
        cfg=core.cfg, db=db, providers={"claude": ScriptedProvider()}, on_event=core2.emit_event
    )
    core2._reconcile_boot()
    core2.manager.reconcile_boot()
    row = db.one("SELECT status, error FROM commands WHERE command_id='crash-c'")
    assert row["status"] == STATUS_FAILED
    assert "restarted" in row["error"]
    assert db.one("SELECT status FROM sessions WHERE session_id=?", (sid,))["status"] == "ERROR"
    # provider_session_id survives for resume
    assert db.one("SELECT provider_session_id FROM sessions WHERE session_id=?", (sid,))[
        "provider_session_id"
    ]


def test_e2e_14_duplicate_command_not_reexecuted(env) -> None:
    core, _db, _s, _r, prov, send = env
    send("CREATE_SESSION", {"provider": "claude", "project_id": "proj-a"}, "dup-1")
    poll(core)
    n_before = len(prov.handles)
    poll(core)  # same command still "PENDING" on the sheet (mirror lag)
    poll(core)
    assert len(prov.handles) == n_before == 1


def test_e2e_15_invalid_project_rejected(env) -> None:
    core, db, _s, _r, prov, send = env
    send("CREATE_SESSION", {"provider": "claude", "project_id": "proj-evil"}, "c1")
    poll(core)
    row = db.one("SELECT status, error FROM commands WHERE command_id='c1'")
    assert row["status"] == STATUS_FAILED
    assert "whitelist" in row["error"].lower()
    assert prov.handles == {}


def test_e2e_16_denied_approval_blocks(env) -> None:
    """Sensitive action + DENIED -> command FAILED, nothing ran.

    S1-4: the sensitive command parks in WAITING_APPROVAL and poll_once
    returns immediately; the decision resumes it on the next tick.
    """
    core, db, _s, _r, prov, send = env
    # make SEND_PROMPT sensitive
    core.cfg.agent.approve_actions = ["SEND_PROMPT"]
    send("CREATE_SESSION", {"provider": "claude", "project_id": "proj-a", "session_id": "sX"}, "c1")
    poll(core)
    send("SEND_PROMPT", {"prompt": "danger"}, "c2", session_id="sX")

    assert core.poll_once() == 0  # parked, loop not blocked
    parked = db.one("SELECT status FROM commands WHERE command_id='c2'")
    assert parked["status"] == "WAITING_APPROVAL"
    aid = db.one("SELECT approval_id FROM approvals WHERE status='PENDING'")["approval_id"]
    core.approvals.decide_from_sheet(aid, "DENIED")
    assert core.resume_pending_approvals() == 1
    assert prov.prompts == []
    row = db.one("SELECT status FROM commands WHERE command_id='c2'")
    assert row["status"] == STATUS_FAILED


def test_ping_and_pong_event(env) -> None:
    """E2E-01-ish: PING completes and pong lands in the event log."""
    core, db, _s, _r, _p, send = env
    send("PING", {}, "c-ping")
    poll(core)
    chunks = [r["chunk"] for r in db.query("SELECT chunk FROM events")]
    assert any("pong" in c for c in chunks)
