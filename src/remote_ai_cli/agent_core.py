"""Agent Core (M04 + M06/M08): orchestration loop over SQLite + Sheets.

Pipeline per command:
  Sheets COMMANDS (PENDING) -> upsert into SQLite (idempotent by command_id)
  -> claim in SQLite (single winner) -> write CLAIMED back to sheet
  -> validate (project whitelist) -> dispatch to SessionManager (Sprint 4)
  -> DONE/FAILED both stores

Action dispatch (M08):
  CREATE_SESSION / SEND_PROMPT / INTERRUPT / TERMINATE / CLOSE_SESSION / PING
  All session-bound actions carry a session_id; CREATE_SESSION carries
  {provider, project_id, title?, cwd?} in its payload.

Recovery invariants:
- Boot resets all CLAIMED -> FAILED("agent restarted") so prompts never
  silently re-run (M12), and provider sessions are reconciled to ERROR.
- Output events go to the events table first (synced=0), then flush to Sheets.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from remote_ai_cli.ansi import strip_ansi
from remote_ai_cli.command_reader import CommandReader
from remote_ai_cli.config import AppConfig
from remote_ai_cli.db import Database
from remote_ai_cli.output_writer import OutputWriter
from remote_ai_cli.repositories import (
    STATUS_DONE,
    STATUS_FAILED,
    CommandRepository,
    EventRepository,
    SessionRepository,
)
from remote_ai_cli.session_manager import SessionError, SessionManager
from remote_ai_cli.sheets_client import SheetsClient
from remote_ai_cli.sheets_schema import HOSTS_COLUMNS

logger = logging.getLogger(__name__)

_OutputSink = Callable[[str, str, str], None]


class AgentCore:
    def __init__(
        self,
        cfg: AppConfig,
        sheets: SheetsClient,
        db: Database,
        command_reader: CommandReader,
        output: OutputWriter,
    ) -> None:
        self.cfg = cfg
        self.sheets = sheets
        self.db = db
        self.commands = command_reader
        self.output = output
        self.cmd_repo = CommandRepository(db)
        self.event_repo = EventRepository(db)
        self.session_repo = SessionRepository(db)
        self._stop = False
        # Injectable sink for unit tests; production uses OutputWriter.
        self._sink: _OutputSink | None = None
        # Session manager (M08) — injected so tests can use a fake provider.
        self.manager: SessionManager | None = None
        # Last retention-purge timestamp; -inf so the first flush may purge.
        self._last_purge: float = float("-inf")

    # --- lifecycle -----------------------------------------------------------

    def run(self) -> None:
        self._reconcile_boot()
        if self.manager is not None:
            self.manager.reconcile_boot()
        self.register_host()
        logger.info("AgentCore running: host=%s", self.cfg.host.id)

        last_poll = 0.0
        last_flush = 0.0
        last_heartbeat = 0.0
        while not self._stop:
            now = time.monotonic()
            if now - last_poll >= self.cfg.polling.command_interval_seconds:
                self.poll_once()
                last_poll = now
            if now - last_flush >= self.cfg.polling.output_flush_interval_seconds:
                self.flush_output_once()
                last_flush = now
            if now - last_heartbeat >= self.cfg.host.heartbeat_interval_seconds:
                self.heartbeat()
                last_heartbeat = now
            time.sleep(1.0)

    def stop(self) -> None:
        self._stop = True
        if self.manager is not None:
            try:
                self.manager.close_all()
            except Exception as exc:
                logger.warning("Closing sessions on shutdown failed: %s", exc)

    # --- boot recovery -------------------------------------------------------

    def _reconcile_boot(self) -> None:
        """Crashed mid-run claims must not silently re-execute (M12)."""
        rows = self.db.query("SELECT command_id FROM commands WHERE status = 'CLAIMED'")
        for row in rows:
            logger.warning("Recovering stale CLAIMED command %s -> FAILED", row["command_id"])
            self.cmd_repo.finish(row["command_id"], STATUS_FAILED, error="agent restarted mid-run")

    # --- command loop ----------------------------------------------------------

    def poll_once(self) -> int:
        """One poll cycle. Returns number of commands executed."""
        try:
            sheet_cmds = self.commands.fetch_pending()
        except Exception as exc:
            logger.warning("Command poll failed: %s", exc)
            return 0

        executed = 0
        for scmd in sheet_cmds:
            row_index = getattr(scmd, "row_index", None)
            is_new = self.cmd_repo.upsert_from_sheet(
                scmd.command_id,
                scmd.created_at,
                scmd.host_id,
                scmd.session_id,
                scmd.action,
                scmd.payload,
                sheet_row=row_index,
            )
            if not is_new:
                # Already known locally; sheet status may lag. Skip re-execution.
                logger.debug("Command %s already in local DB — skipping", scmd.command_id)
                continue
            if self.execute_command(scmd.command_id):
                executed += 1
        return executed

    def execute_command(self, command_id: str) -> bool:
        """Claim from SQLite, validate, execute, finish. Returns True if executed."""
        if not self.cmd_repo.claim(command_id, self.cfg.host.id):
            logger.info("Command %s not claimable locally — skipping", command_id)
            return False

        row = self.db.one("SELECT * FROM commands WHERE command_id = ?", (command_id,))
        if row is None:
            return False
        session_id = row["session_id"]
        sheet_row = getattr(row, "sheet_row", None)

        try:
            self._validate(row)
            self._mark_sheet_claimed(command_id, sheet_row)
            self._execute(row)
            self.cmd_repo.finish(command_id, STATUS_DONE)
            self._sheet_finish(command_id, STATUS_DONE, row_index=sheet_row)
            self.emit_event(session_id, "system", f"[agent] command {command_id} done")
            return True
        except Exception as exc:
            logger.exception("Command %s failed", command_id)
            self.cmd_repo.finish(command_id, STATUS_FAILED, error=str(exc))
            self._sheet_finish(command_id, STATUS_FAILED, error=str(exc), row_index=sheet_row)
            return False

    def _validate(self, row: sqlite3.Row) -> None:
        """Security gate (early M11): project whitelist before any execution."""
        action = row["action"].upper()

        if action == "CREATE_SESSION":
            # New session: the project arrives in the payload, whitelist here.
            project_id = str(_parse_payload(row["payload"]).get("project_id", ""))
            if not self.session_repo.is_project_allowed(project_id):
                raise PermissionError(f"Project {project_id} not whitelisted (E2E-15)")
            return

        session_id = row["session_id"]
        if not session_id:
            return  # host-level commands have no project
        sess = self.session_repo.get(session_id)
        if sess is None:
            raise ValueError(f"Unknown session {session_id}")
        if not self.session_repo.is_project_allowed(sess["project_id"]):
            raise PermissionError(f"Project {sess['project_id']} not whitelisted (E2E-15)")

    def _execute(self, row: sqlite3.Row) -> None:
        """Dispatch one command to the Session Manager (Sprint 4 / M08)."""
        action = row["action"].upper()
        payload: dict[str, Any] = _parse_payload(row["payload"])
        session_id = row["session_id"]

        if action == "PING":
            self.emit_event(session_id, "system", "[agent] pong")
            return

        manager = self.manager
        if manager is None:
            raise RuntimeError("SessionManager not configured — cannot run " + action)

        try:
            if action == "CREATE_SESSION":
                self._handle_create_session(manager, payload)
            elif action == "SEND_PROMPT":
                self._require_session(session_id)
                manager.send_prompt(session_id, str(payload.get("prompt", "")))
            elif action == "INTERRUPT":
                self._require_session(session_id)
                manager.interrupt(session_id)
            elif action in ("TERMINATE", "CLOSE_SESSION"):
                if not session_id:
                    raise SessionError("TERMINATE/CLOSE_SESSION requires a session_id")
                manager.terminate(session_id)
            else:
                raise SessionError(f"Unknown action {action!r}")
        except SessionError:
            raise
        except Exception as exc:
            raise RuntimeError(f"{action} failed: {exc}") from exc

    def _handle_create_session(self, manager: SessionManager, payload: dict[str, Any]) -> None:
        project_id = str(payload.get("project_id", ""))
        provider = str(payload.get("provider", "claude"))
        title = str(payload.get("title", ""))
        session_id = manager.create(
            project_id=project_id,
            provider=provider,
            title=title,
            payload=payload,
        )
        # Echo back so machine B learns the agent-generated session id.
        self.emit_event(
            session_id,
            "system",
            f"[agent] session created: {session_id} (provider={provider})",
        )

    def _require_session(self, session_id: str) -> None:
        if not session_id:
            raise SessionError("This action requires a session_id")

    # --- output loop ------------------------------------------------------------

    def emit_event(self, session_id: str, stream: str, text: str) -> None:
        """Persist event to SQLite first (recovery), then buffer for Sheets.

        ANSI escapes are stripped at the boundary (M10): Sheets cells hold
        plain text; the sidebar renders what it receives as-is.
        """
        text = strip_ansi(text)
        seq = self.event_repo.append(
            event_id=f"{self.cfg.host.id}:{int(time.time() * 1000)}:{seq_suffix()}",
            host_id=self.cfg.host.id,
            session_id=session_id,
            stream=stream,
            chunk=text,
        )
        if self._sink is not None:
            self._sink(session_id, stream, text)
        elif self.output is not None:
            self.output.write(session_id, stream, text)
        logger.debug("Event %s buffered", seq)

    def flush_output_once(self) -> None:
        """Push unsynced events to Sheets; mark synced on success."""
        rows = self.event_repo.unsynced(limit=self.cfg.polling.max_rows_per_flush)
        if not rows:
            return
        batch = [
            [
                r["event_id"],
                r["seq"],
                r["host_id"],
                r["session_id"],
                r["stream"],
                r["chunk"],
                r["ts"],
                "TRUE",
            ]
            for r in rows
        ]
        try:
            self.sheets.append_rows("OUTPUT", batch)
        except Exception as exc:
            logger.warning("Event flush failed (%d kept): %s", len(rows), exc)
            return
        self.event_repo.mark_synced([r["seq"] for r in rows])
        logger.debug("Flushed %d events to Sheets", len(rows))
        self.purge_old_events()

    def purge_old_events(self) -> int:
        """Retention policy (M10): drop synced events older than N days from
        SQLite and remove their rows from the OUTPUT sheet.

        Sheet rows are found by scanning event_id (column A) — OUTPUT is the
        fastest-growing sheet and must not grow unbounded. Runs at most once
        per process lifetime per day; cheap when there is nothing to purge.
        """
        days = self.cfg.agent.output_retention_days
        if days <= 0:
            return 0
        now = time.monotonic()
        if now - self._last_purge < 86400:
            return 0
        self._last_purge = now

        removed = self.event_repo.purge_older_than(days)
        if removed:
            logger.info("Purged %d synced events older than %d days", removed, days)
        self._purge_output_sheet(days)
        return removed

    def _purge_output_sheet(self, days: int) -> None:
        """Delete OUTPUT sheet rows older than the retention window."""
        cutoff = datetime.now(UTC).timestamp() - days * 86400
        cutoff_iso = datetime.fromtimestamp(cutoff, tz=UTC).isoformat()
        try:
            rows = self.sheets.read_sheet("OUTPUT")
        except Exception as exc:
            logger.debug("OUTPUT sheet scan for purge failed: %s", exc)
            return
        stale_rows: list[int] = []
        for idx, row in enumerate(rows[1:], start=2):  # row 1 = header
            ts = row[6] if len(row) > 6 else ""
            try:
                ts_dt = datetime.fromisoformat(ts)
            except (ValueError, TypeError):
                continue
            if ts_dt.tzinfo is None:
                ts_dt = ts_dt.replace(tzinfo=UTC)
            if ts_dt.timestamp() < cutoff:
                stale_rows.append(idx)
        if not stale_rows:
            return
        # Clear in contiguous blocks to keep batchUpdate requests small.
        # `None` sentinel flushes the final block after the loop.
        block_start = stale_rows[0]
        prev = stale_rows[0]
        for r in [*stale_rows[1:], None]:
            if r is not None and r == prev + 1:
                prev = r
                continue
            self.sheets.batch_update(
                [
                    {
                        "range": f"OUTPUT!A{block_start}:H{prev}",
                        "values": [[""] * 8 for _ in range(prev - block_start + 1)],
                    }
                ]
            )
            block_start, prev = (r, r) if r is not None else (0, 0)
        logger.info(
            "Cleared %d stale OUTPUT sheet rows (older than %s)",
            len(stale_rows),
            cutoff_iso[:10],
        )

    # --- heartbeat / registry ------------------------------------------------------

    def heartbeat(self) -> None:
        try:
            self.register_host()
        except Exception as exc:
            logger.warning("Heartbeat failed: %s", exc)

    def register_host(self) -> None:
        now = datetime.now(UTC).isoformat()
        self.db.execute(
            """INSERT INTO hosts (host_id, name, status, last_heartbeat, agent_version,
                                  registered_at)
               VALUES (?, ?, 'ONLINE', ?, ?, ?)
               ON CONFLICT(host_id) DO UPDATE SET
                 status = 'ONLINE', last_heartbeat = excluded.last_heartbeat""",
            (self.cfg.host.id, self.cfg.host.name, now, "0.1.0", now),
        )
        # Mirror to sheet (best effort; sheet is a view, DB is truth)
        try:
            sheet_rows = self.sheets.read_sheet("HOSTS")
            host_row = [self.cfg.host.id, self.cfg.host.name, "ONLINE", now, "0.1.0", now]
            for idx, srow in enumerate(sheet_rows[1:], start=2):
                if srow and srow[0] == self.cfg.host.id:
                    self.sheets.batch_update(
                        [
                            {
                                "range": (f"HOSTS!A{idx}:{_col_letter(len(HOSTS_COLUMNS))}{idx}"),
                                "values": [host_row],
                            }
                        ]
                    )
                    return
            self.sheets.append_rows("HOSTS", [host_row])
        except Exception as exc:
            logger.debug("Host sheet mirror failed: %s", exc)

    # --- sheet mirrors ---------------------------------------------------------------

    def _mark_sheet_claimed(self, command_id: str, row_index: int | None = None) -> None:
        if row_index is None:
            return
        now = datetime.now(UTC).isoformat()
        try:
            self.sheets.batch_update(
                [
                    {
                        "range": f"COMMANDS!G{row_index}:I{row_index}",
                        "values": [["CLAIMED", self.cfg.host.id, now]],
                    }
                ]
            )
        except Exception as exc:
            logger.debug("Sheet claim mirror failed: %s", exc)

    def _sheet_finish(
        self, command_id: str, status: str, error: str = "", row_index: int | None = None
    ) -> None:
        if row_index is None:
            return
        now = datetime.now(UTC).isoformat()
        try:
            self.sheets.batch_update(
                [
                    {
                        "range": f"COMMANDS!G{row_index}:K{row_index}",
                        "values": [[status, self.cfg.host.id, "", now, error[:4000]]],
                    }
                ]
            )
        except Exception as exc:
            logger.debug("Sheet finish mirror failed: %s", exc)


_seq_counter = 0


def _parse_payload(raw: object) -> dict[str, Any]:
    """commands.payload is a JSON string in SQLite; tolerate junk defensively."""
    if not raw:
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    try:
        parsed = json.loads(str(raw))
    except (ValueError, TypeError):
        logger.warning("Command payload is not valid JSON — treating as empty")
        return {}
    return parsed if isinstance(parsed, dict) else {}


def seq_suffix() -> int:
    global _seq_counter
    _seq_counter += 1
    return _seq_counter


def _col_letter(n: int) -> str:
    letter = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letter = chr(65 + rem) + letter
    return letter
