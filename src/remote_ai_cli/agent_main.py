"""Agent entry point: wiring for AgentCore (M04) + SessionManager (M06/M08).

Composition root: config -> logging -> SQLite -> Sheets -> providers -> loops.
Business logic lives in agent_core.AgentCore / session_manager.SessionManager;
this file only assembles it.
"""

from __future__ import annotations

import logging
import signal

from remote_ai_cli.agent_core import AgentCore
from remote_ai_cli.command_reader import CommandReader
from remote_ai_cli.config import PROJECT_ROOT, AppConfig, load_config
from remote_ai_cli.db import Database
from remote_ai_cli.logging_setup import setup_logging
from remote_ai_cli.output_writer import OutputWriter
from remote_ai_cli.providers.base import SessionProvider
from remote_ai_cli.session_manager import SessionManager
from remote_ai_cli.sheets_client import SheetsClient

logger = logging.getLogger(__name__)


def build_providers(cfg: AppConfig) -> dict[str, SessionProvider]:
    """Instantiate enabled provider adapters (M06: claude, M07: codex)."""
    providers: dict[str, SessionProvider] = {}
    cc = cfg.agent.claude
    if cc.enabled:
        from remote_ai_cli.providers.claude_provider import ClaudeProvider

        providers["claude"] = ClaudeProvider(
            claude_exe=cc.exe or None,
            permission_mode=cc.permission_mode,
            allowed_tools=cc.allowed_tools,
            startup_timeout=cc.startup_timeout_seconds,
        )
    cx = cfg.agent.codex
    if cx.enabled:
        from remote_ai_cli.providers.codex_provider import CodexProvider

        providers["codex"] = CodexProvider(
            codex_exe=cx.exe or None,
            approval_policy=cx.approval_policy,
            sandbox=cx.sandbox,
            model=cx.model,
            startup_timeout=cx.startup_timeout_seconds,
            approval_timeout=cx.approval_timeout_seconds,
        )
    return providers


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
    # Session events flow through AgentCore.emit_event (SQLite first, then batch).
    manager = SessionManager(
        cfg=cfg,
        db=db,
        providers=build_providers(cfg),
        on_event=core.emit_event,
        max_sessions=cfg.agent.max_sessions,
    )
    core.manager = manager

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
