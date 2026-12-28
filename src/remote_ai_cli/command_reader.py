"""Command queue reader: fetch PENDING commands and claim them atomically.

Claim protocol (avoids two workers / retries double-executing a command):
1. Read COMMANDS rows with status == PENDING and not expired.
2. Claim via batchUpdate: write CLAIMED + claimed_by + claimed_at to the row.
3. Re-read the claimed row; only proceed if status is still CLAIMED and
   claimed_by == this host (last-writer-wins guard against races).

Commands older than command_ttl_seconds and still PENDING are marked EXPIRED.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from remote_ai_cli.sheets_client import SheetsClient
from remote_ai_cli.sheets_schema import COMMANDS_COLUMNS

logger = logging.getLogger(__name__)

STATUS_PENDING = "PENDING"
STATUS_CLAIMED = "CLAIMED"
STATUS_EXPIRED = "EXPIRED"


@dataclass
class Command:
    command_id: str
    created_at: str
    host_id: str
    session_id: str
    action: str
    payload: dict[str, Any] = field(default_factory=dict)
    status: str = STATUS_PENDING
    row_index: int = -1  # 1-based sheet row (header is row 1)


def _parse_ts(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


class CommandReader:
    def __init__(
        self,
        client: SheetsClient,
        host_id: str,
        command_ttl_seconds: int = 300,
    ) -> None:
        self._client = client
        self._host_id = host_id
        self._ttl = timedelta(seconds=command_ttl_seconds)

    def fetch_pending(self) -> list[Command]:
        """Return unexpired PENDING commands for this host, plus mark stale ones EXPIRED."""
        rows = self._client.read_sheet("COMMANDS")
        now = datetime.now(UTC)
        commands: list[Command] = []
        stale_updates: list[dict[str, Any]] = []

        for idx, row in enumerate(rows[1:], start=2):  # row 1 = header
            padded = row + [""] * (len(COMMANDS_COLUMNS) - len(row))
            record = dict(zip(COMMANDS_COLUMNS, padded, strict=True))
            if record["status"] != STATUS_PENDING or record["host_id"] != self._host_id:
                continue

            created = _parse_ts(record["created_at"])
            if created is not None and created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
            if created is not None and now - created > self._ttl:
                stale_updates.append(
                    {
                        "range": f"COMMANDS!G{idx}",
                        "values": [[STATUS_EXPIRED]],
                    }
                )
                logger.info(
                    "Command %s expired (created %s)", record["command_id"], record["created_at"]
                )
                continue

            try:
                payload = json.loads(record["payload"]) if record["payload"] else {}
            except json.JSONDecodeError:
                logger.warning(
                    "Command %s has invalid JSON payload — skipping", record["command_id"]
                )
                stale_updates.append({"range": f"COMMANDS!G{idx}", "values": [["FAILED"]]})
                continue

            commands.append(
                Command(
                    command_id=record["command_id"],
                    created_at=record["created_at"],
                    host_id=record["host_id"],
                    session_id=record["session_id"],
                    action=record["action"],
                    payload=payload,
                    row_index=idx,
                )
            )

        if stale_updates:
            self._client.batch_update(stale_updates)
        return commands

    def claim(self, command: Command) -> bool:
        """Atomically mark a command CLAIMED by this host.

        Returns True only if this host's claim is the one observed afterwards.
        """
        now = datetime.now(UTC).isoformat()
        row = command.row_index
        self._client.batch_update(
            [
                {
                    "range": f"COMMANDS!G{row}:I{row}",
                    "values": [[STATUS_CLAIMED, self._host_id, now]],
                },
            ]
        )
        # Verify (guards against concurrent claimants / our own retried write)
        rows = self._client.read_range("COMMANDS", f"A{row}:I{row}")
        if not rows:
            return False
        padded = rows[0] + [""] * (len(COMMANDS_COLUMNS) - len(rows[0]))
        record = dict(zip(COMMANDS_COLUMNS, padded, strict=True))
        return record["status"] == STATUS_CLAIMED and record["claimed_by"] == self._host_id

    def finish(self, command: Command, status: str, error: str = "") -> None:
        """Mark command DONE/FAILED with finish timestamp."""
        row = command.row_index
        now = datetime.now(UTC).isoformat()
        self._client.batch_update(
            [
                {
                    "range": f"COMMANDS!G{row}:K{row}",
                    "values": [[status, command.host_id, "", now, error[:45000]]],
                },
            ]
        )
