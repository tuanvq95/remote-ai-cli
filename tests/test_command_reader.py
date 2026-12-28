"""Tests for command fetch/claim/finish logic with a fake Sheets client."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from remote_ai_cli.command_reader import CommandReader
from remote_ai_cli.sheets_schema import COMMANDS_COLUMNS

HOST = "host-a1"


class FakeClient:
    """In-memory COMMANDS sheet. Rows list = sheet content incl. header."""

    def __init__(self) -> None:
        self.rows: list[list[str]] = [list(COMMANDS_COLUMNS)]
        self.updates: list[dict[str, object]] = []

    def read_sheet(self, sheet: str) -> list[list[str]]:
        return [r[:] for r in self.rows]

    def read_range(self, sheet: str, cell_range: str) -> list[list[str]]:
        # Parse "A{row}:I{row}" or "COMMANDS!A5:I5"
        cells = cell_range.split("!")[-1]
        row = int("".join(c for c in cells.split(":")[0] if c.isdigit()))
        rows = self.rows[row - 1 : row]
        return [r[:] for r in rows]

    def batch_update(self, data: list[dict[str, object]], **kwargs: object) -> None:
        self.updates.extend(data)
        for item in data:
            rng = str(item["range"])
            cells = rng.split("!")[-1]  # e.g. "G5:I5"
            row = int("".join(c for c in cells.split(":")[0] if c.isdigit()))
            values = item["values"][0]  # type: ignore[index]
            # Range like "COMMANDS!G5:I5" -> columns G..I = indexes 6..8
            start_col = cells.split(":")[0][0]
            start = ord(start_col) - ord("A")
            while len(self.rows) < row:
                self.rows.append([])
            cur = self.rows[row - 1]
            for offset, val in enumerate(values):
                idx = start + offset
                while len(cur) <= idx:
                    cur.append("")
                cur[idx] = str(val)


def _add_command(
    client: FakeClient,
    command_id: str = "cmd-1",
    action: str = "PING",
    status: str = "PENDING",
    created_at: str | None = None,
    host_id: str = HOST,
    payload: dict | None = None,
) -> None:
    ts = created_at or datetime.now(UTC).isoformat()
    client.rows.append(
        [
            command_id,
            ts,
            host_id,
            "sess-1",
            action,
            json.dumps(payload or {}),
            status,
            "",
            "",
            "",
            "",
        ]
    )


def test_fetch_pending_returns_commands_for_this_host() -> None:
    client = FakeClient()
    _add_command(client, "cmd-1")
    _add_command(client, "cmd-2", host_id="other-host")
    reader = CommandReader(client, host_id=HOST)  # type: ignore[arg-type]
    cmds = reader.fetch_pending()
    assert [c.command_id for c in cmds] == ["cmd-1"]
    assert cmds[0].row_index == 2


def test_claim_then_finish_updates_row() -> None:
    client = FakeClient()
    _add_command(client)
    reader = CommandReader(client, host_id=HOST)  # type: ignore[arg-type]
    cmd = reader.fetch_pending()[0]
    assert reader.claim(cmd) is True
    assert client.rows[1][COMMANDS_COLUMNS.index("status")] == "CLAIMED"
    reader.finish(cmd, "DONE")
    assert client.rows[1][COMMANDS_COLUMNS.index("status")] == "DONE"


def test_expired_commands_are_marked_expired_and_skipped() -> None:
    client = FakeClient()
    old = (datetime.now(UTC) - timedelta(seconds=600)).isoformat()
    _add_command(client, created_at=old)
    reader = CommandReader(client, host_id=HOST, command_ttl_seconds=300)  # type: ignore[arg-type]
    cmds = reader.fetch_pending()
    assert cmds == []
    assert client.rows[1][COMMANDS_COLUMNS.index("status")] == "EXPIRED"


def test_invalid_json_payload_marks_failed() -> None:
    client = FakeClient()
    _add_command(client)
    client.rows[1][COMMANDS_COLUMNS.index("payload")] = "not-json{{"
    reader = CommandReader(client, host_id=HOST)  # type: ignore[arg-type]
    cmds = reader.fetch_pending()
    assert cmds == []
    assert client.rows[1][COMMANDS_COLUMNS.index("status")] == "FAILED"


def test_claim_verify_fails_when_status_changed_by_someone_else() -> None:
    client = FakeClient()
    _add_command(client)
    reader = CommandReader(client, host_id=HOST)  # type: ignore[arg-type]
    cmd = reader.fetch_pending()[0]

    # Simulate a concurrent worker claiming first: hijack after our write
    original = client.batch_update
    hijacked = {"done": False}

    def hijack(data, **kwargs):  # type: ignore[no-untyped-def]
        original(data, **kwargs)
        if not hijacked["done"] and client.rows[1][COMMANDS_COLUMNS.index("status")] == "CLAIMED":
            hijacked["done"] = True
            # Another host steals the claim
            client.rows[1][COMMANDS_COLUMNS.index("claimed_by")] = "thief"

    client.batch_update = hijack  # type: ignore[method-assign]
    assert reader.claim(cmd) is False
