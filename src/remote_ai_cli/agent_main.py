"""Agent entry point: wiring for AgentCore (M04).

Composition root: config -> logging -> SQLite -> Sheets -> loops.
Business logic lives in agent_core.AgentCore; this file only assembles it.
"""

from __future__ import annotations

import logging
import signal

from remote_ai_cli.agent_core import AgentCore
from remote_ai_cli.command_reader import CommandReader
from remote_ai_cli.config import PROJECT_ROOT, load_config
from remote_ai_cli.db import Database
from remote_ai_cli.logging_setup import setup_logging
from remote_ai_cli.output_writer import OutputWriter
from remote_ai_cli.sheets_client import SheetsClient

logger = logging.getLogger(__name__)


def main() -> None:
    try:
        cfg = load_config()
    except (ValueError, FileNotFoundError) as exc:
        # Config problems: one actionable line, no traceback
        raise SystemExit(f"[rai-agent] Config error: {exc}") from exc

    setup_logging(cfg.logging)

    db = Database(PROJECT_ROOT / "data" / "agent.sqlite")
    sheets = SheetsClient(cfg.spreadsheet_id, cfg.credentials_path)
    commands = CommandReader(
        sheets,
        host_id=cfg.host.id,
        command_ttl_seconds=cfg.agent.command_ttl_seconds,
    )
    output = OutputWriter(
        sheets,
        host_id=cfg.host.id,
        max_chunk_chars=cfg.polling.max_chunk_chars,
    )

    core = AgentCore(
        cfg=cfg,
        sheets=sheets,
        db=db,
        command_reader=commands,
        output=output,
    )

    stop = False

    def _handle_signal(signum: int, frame: object) -> None:
        nonlocal stop
        logger.info("Signal %s received — shutting down", signum)
        stop = True
        core.stop()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    if not sheets.health_check():
        logger.error("Sheets health check failed — check credentials and spreadsheet id")
        raise SystemExit(1)

    try:
        core.run()
    finally:
        logger.info("Final event flush")
        _final_flush(core, output)
        db.close()


def _final_flush(core: AgentCore, output: OutputWriter) -> None:
    output.flush()
    core.flush_output_once()


if __name__ == "__main__":
    main()
