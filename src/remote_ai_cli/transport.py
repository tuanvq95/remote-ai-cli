"""Transport interface (S1-1): everything AgentCore needs from the outside
world, so the SheetsAPI client can be swapped for the Apps Script Web App
client without touching the core.

SheetsAPIAdapter implements the interface over the old direct-Sheets client
(kept until S3 replaces it); future AppsScriptAdapter uses doPost(actions).
"""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from remote_ai_cli.command_reader import CommandReader


@dataclass
class RemoteCommand:
    """One pending command as seen by the agent."""

    command_id: str
    created_at: str
    host_id: str
    session_id: str
    action: str
    payload: dict[str, Any] = field(default_factory=dict)
    # Transport-specific handle (e.g. sheet row) used for status mirroring.
    ref: Any = None


class Transport(Protocol):
    """Agent <-> remote store contract."""

    # --- commands ---------------------------------------------------------------

    def fetch_commands(self) -> list[RemoteCommand]:
        """Pending, unexpired commands for this host (order: oldest first)."""
        ...

    def mark_claimed(self, ref: Any) -> None:
        """Best-effort: a command was claimed by this agent."""
        ...

    def mark_finished(self, ref: Any, status: str, error: str = "") -> None:
        """Best-effort: terminal command status."""
        ...

    # --- output -------------------------------------------------------------------

    def append_output(self, rows: list[list[Any]]) -> None:
        """Append output event rows (batch). Raises on failure (kept for retry)."""
        ...

    # --- mirrors (all best-effort; never raise into the core) ---------------------

    def mirror_host(self, row: list[Any]) -> None:
        """Upsert the host heartbeat row."""
        ...

    def mirror_session(self, session_id: str, row: dict[str, Any]) -> None:
        """Upsert one session's status row."""
        ...

    def mirror_approval_new(self, row: dict[str, Any]) -> None:
        """Append a new approval row."""
        ...

    def mirror_approval_decided(self, approval_id: str, status: str, decided_by: str) -> None:
        """Update an approval decision."""
        ...

    # --- approvals (command-level decisions arrive as APPROVE/DENY actions;
    # the sheet-level sweep is only for the legacy SheetsAPI adapter) -----------

    def poll_approval_decisions(self) -> list[tuple[str, str, str, str]]:
        """(approval_id, status, decided_by, detail) tuples from the sheet, if any."""
        ...

    # --- housekeeping ---------------------------------------------------------------

    def health_check(self) -> bool: ...

    def purge_output_rows(self, cutoff_iso: str) -> None:
        """Remove output rows older than the retention cutoff (legacy adapter)."""
        ...


class SheetsAPIAdapter:
    """Transport over direct Google Sheets API access (S1-S2 legacy).

    Every mirror is best-effort: the core must survive transport failures.
    """

    def __init__(self, reader: CommandReader, sheets: Any) -> None:
        # reader: legacy CommandReader (S2); sheets: legacy SheetsClient.
        self.reader = reader
        self.sheets = sheets

    # --- commands ------------------------------------------------------------------

    def fetch_commands(self) -> list[RemoteCommand]:
        cmds = self.reader.fetch_pending()
        return [
            RemoteCommand(
                command_id=c.command_id,
                created_at=c.created_at,
                host_id=c.host_id,
                session_id=c.session_id,
                action=c.action,
                payload=c.payload,
                ref=c.row_index,
            )
            for c in cmds
        ]

    def mark_claimed(self, ref: Any) -> None:
        if ref is None:
            return
        with suppress(Exception):
            self._update_cell(ref, 7, "CLAIMED")

    def mark_finished(self, ref: Any, status: str, error: str = "") -> None:
        if ref is None:
            return
        with suppress(Exception):
            self._update_cell(ref, 7, status)

    def _update_cell(self, row_index: int, col: int, value: str) -> None:
        self.sheets.batch_update([{"range": f"COMMANDS!{col}{row_index}", "values": [[value]]}])

    # --- output -----------------------------------------------------------------------

    def append_output(self, rows: list[list[Any]]) -> None:
        self.sheets.append_rows("OUTPUT", [r[:8] for r in rows])

    # --- mirrors ------------------------------------------------------------------------

    def mirror_host(self, row: list[Any]) -> None:
        try:
            existing = self.sheets.read_sheet("HOSTS")
            for idx, srow in enumerate(existing[1:], start=2):
                if srow and str(srow[0]) == str(row[0]):
                    self.sheets.batch_update([{"range": f"HOSTS!A{idx}:F{idx}", "values": [row]}])
                    return
            self.sheets.append_rows("HOSTS", [row])
        except Exception:
            pass

    def mirror_session(self, session_id: str, row: dict[str, Any]) -> None:
        try:
            existing = self.sheets.read_sheet("SESSIONS")
            headers = existing[0] if existing else []
            for idx, srow in enumerate(existing[1:], start=2):
                if srow and str(srow[0]) == session_id:
                    values = [row.get(h, "") for h in headers]
                    self.sheets.batch_update(
                        [
                            {
                                "range": f"SESSIONS!A{idx}:{_col(len(headers))}{idx}",
                                "values": [values],
                            }
                        ]
                    )
                    return
            values = [row.get(h, "") for h in headers]
            self.sheets.append_rows("SESSIONS", [values])
        except Exception:
            pass

    def mirror_approval_new(self, row: dict[str, Any]) -> None:
        try:
            values = [
                row.get(k, "")
                for k in (
                    "approval_id",
                    "created_at",
                    "host_id",
                    "session_id",
                    "command_id",
                    "action",
                    "detail",
                    "status",
                    "decided_by",
                    "decided_at",
                )
            ]
            self.sheets.append_rows("APPROVALS", [values])
        except Exception:
            pass

    def mirror_approval_detail(self, approval_id: str, detail: str) -> None:
        """Store a provider-level approval id in the detail column (best-effort)."""
        try:
            existing = self.sheets.read_sheet("APPROVALS")
            for idx, srow in enumerate(existing[1:], start=2):
                if srow and str(srow[0]) == approval_id:
                    self.sheets.batch_update([{"range": f"APPROVALS!G{idx}", "values": [[detail]]}])
                    return
        except Exception:
            pass

    def mirror_approval_decided(self, approval_id: str, status: str, decided_by: str) -> None:
        try:
            existing = self.sheets.read_sheet("APPROVALS")
            for idx, srow in enumerate(existing[1:], start=2):
                if srow and str(srow[0]) == approval_id:
                    self.sheets.batch_update(
                        [
                            {
                                "range": f"APPROVALS!H{idx}:J{idx}",
                                "values": [[status, decided_by, ""]],
                            }
                        ]
                    )
                    return
        except Exception:
            pass

    # --- approvals -----------------------------------------------------------------------

    def poll_approval_decisions(self) -> list[tuple[str, str, str, str]]:
        """Sheet-level decisions: (approval_id, status, decided_by, detail).
        Detail carries the provider-level approval id for mid-turn approvals."""
        out: list[tuple[str, str, str, str]] = []
        try:
            rows = self.sheets.read_sheet("APPROVALS")
        except Exception:
            return out
        for srow in rows[1:]:
            if len(srow) < 8:
                continue
            status = str(srow[7]).strip().upper()
            if status not in ("APPROVED", "DENIED"):
                continue
            decided_by = str(srow[8]) if len(srow) > 8 else ""
            detail = str(srow[6]) if len(srow) > 6 else ""
            out.append((str(srow[0]), status, decided_by, detail))
        return out

    # --- housekeeping -------------------------------------------------------------------------

    def health_check(self) -> bool:
        try:
            self.sheets.read_sheet("CONFIG")
            return True
        except Exception:
            return False

    def purge_output_rows(self, cutoff_iso: str) -> None:
        """Blank OUTPUT rows older than the cutoff (contiguous-block writes)."""
        try:
            rows = self.sheets.read_sheet("OUTPUT")
        except Exception:
            return
        cutoff = _parse_iso(cutoff_iso)
        if cutoff is None:
            return
        stale_rows: list[int] = []
        for idx, row in enumerate(rows[1:], start=2):
            if len(row) < 7 or not row[6]:
                continue
            ts = _parse_iso(str(row[6]))
            if ts is not None and ts < cutoff:
                stale_rows.append(idx)
        if not stale_rows:
            return
        # Clear in contiguous blocks to keep batchUpdate requests small.
        block_start = prev = stale_rows[0]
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


def _parse_iso(value: str) -> float | None:
    try:
        dt = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


def _col(n: int) -> str:
    letter = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letter = chr(65 + rem) + letter
    return letter
