"""Agent entry point: wiring for AgentCore (M04) + SessionManager (M06/M08).

Composition root: config -> logging -> SQLite -> transport -> providers -> loops.
Business logic lives in agent_core.AgentCore / session_manager.SessionManager;
this file only assembles it.
"""

from __future__ import annotations

import logging
import signal
from contextlib import suppress

from remote_ai_cli.agent_core import AgentCore
from remote_ai_cli.command_reader import CommandReader
from remote_ai_cli.config import PROJECT_ROOT, AppConfig, load_config
from remote_ai_cli.db import Database
from remote_ai_cli.logging_setup import setup_logging
from remote_ai_cli.projects import ProjectRegistry
from remote_ai_cli.providers.base import SessionProvider
from remote_ai_cli.session_manager import SessionManager, attach_approval_recorder
from remote_ai_cli.sheets_client import SheetsClient
from remote_ai_cli.transport import SheetsAPIAdapter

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


def build_transport(cfg: AppConfig) -> object:
    """S3: Apps Script Web App transport when configured; legacy Sheets API
    otherwise (kept until S3-7 removes it)."""
    if cfg.apps_script.url:
        import os

        from remote_ai_cli.apps_script_client import AppsScriptClient
        from remote_ai_cli.transport_apps_script import AppsScriptTransport

        token = os.environ.get("RAI_AGENT_TOKEN", "")
        client = AppsScriptClient(
            url=cfg.apps_script.url,
            token=token,
            host_id=cfg.host.id,
            timeout=cfg.apps_script.request_timeout_seconds,
            max_retries=cfg.apps_script.max_retries,
        )
        return AppsScriptTransport(
            client=client,
            host_id=cfg.host.id,
            max_output_rows_per_sync=cfg.polling.max_rows_per_flush,
        )
    sheets = SheetsClient(cfg.spreadsheet_id, cfg.credentials_path)
    commands = CommandReader(
        sheets,
        host_id=cfg.host.id,
        command_ttl_seconds=cfg.agent.command_ttl_seconds,
    )
    return SheetsAPIAdapter(reader=commands, sheets=sheets)


def main() -> None:
    try:
        cfg = load_config()
    except (ValueError, FileNotFoundError) as exc:
        # Config problems: one actionable line, no traceback
        raise SystemExit(f"[rai-agent] Config error: {exc}") from exc

    setup_logging(cfg.logging)

    db = Database(PROJECT_ROOT / "data" / "agent.sqlite")
    # S1-2: machine-A config is the authoritative project whitelist.
    ProjectRegistry(cfg, db).sync()

    transport = build_transport(cfg)

    core = AgentCore(cfg=cfg, transport=transport, db=db)  # type: ignore[arg-type]
    # Session events flow through AgentCore.emit_event (SQLite first, then batch).
    manager = SessionManager(
        cfg=cfg,
        db=db,
        providers=build_providers(cfg),
        on_event=core.emit_event,
        max_sessions=cfg.agent.max_sessions,
    )
    core.manager = manager
    # B5/S4-2: provider mid-turn approvals get an approvals row so /ok /no
    # and the sheet have something to decide on.
    attach_approval_recorder(manager, core.record_provider_approval)
    manager.on_turn_end = core.finish_turn

    stop = False

    def _handle_signal(signum: int, frame: object) -> None:
        nonlocal stop
        logger.info("Signal %s received — shutting down", signum)
        stop = True
        core.stop()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    if not transport.health_check():  # type: ignore[attr-defined]
        logger.error(
            "Health check failed — check RAI_WEBAPP_URL / RAI_AGENT_TOKEN "
            "(or legacy Sheets credentials)"
        )
        raise SystemExit(1)

    # Web App transport only: the legacy Sheets API path has no layout setup.
    if setup_layout := getattr(transport, "setup_layout", None):
        setup_layout()

    try:
        core.run()
    finally:
        # S1-5 (B7): one output path — the events table is the buffer;
        # a final flush ships whatever is left. No OutputWriter, no dupes.
        logger.info("Final event flush")
        core.flush_output_once()
        with suppress(Exception):
            core._flush_transport()
        db.close()


if __name__ == "__main__":
    main()
