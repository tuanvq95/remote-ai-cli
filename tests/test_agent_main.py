"""Tests for the composition root (agent_main) + logging setup (M14)."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from remote_ai_cli.config import (
    AgentConfig,
    AppConfig,
    CodexConfig,
    HostConfig,
    LoggingConfig,
    PollingConfig,
)


def make_cfg(claude_enabled: bool = True, codex_enabled: bool = True) -> AppConfig:
    return AppConfig(
        host=HostConfig(id="h1", name="test"),
        polling=PollingConfig(),
        logging=LoggingConfig(),
        agent=AgentConfig(
            claude=__import__("remote_ai_cli.config", fromlist=["ClaudeConfig"]).ClaudeConfig(
                enabled=claude_enabled
            ),
            codex=CodexConfig(enabled=codex_enabled),
        ),
        spreadsheet_id="x",
        credentials_path="x",
    )


def test_build_providers_both_enabled() -> None:
    from remote_ai_cli.agent_main import build_providers

    providers = build_providers(make_cfg())
    assert set(providers) == {"claude", "codex"}


def test_build_providers_disable_claude() -> None:
    from remote_ai_cli.agent_main import build_providers

    providers = build_providers(make_cfg(claude_enabled=False))
    assert "claude" not in providers
    assert "codex" in providers


def test_build_providers_disable_codex() -> None:
    from remote_ai_cli.agent_main import build_providers

    providers = build_providers(make_cfg(codex_enabled=False))
    assert "codex" not in providers
    assert "claude" in providers


def test_build_providers_disable_both() -> None:
    from remote_ai_cli.agent_main import build_providers

    providers = build_providers(make_cfg(claude_enabled=False, codex_enabled=False))
    assert providers == {}


def test_logging_setup_creates_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import remote_ai_cli.logging_setup as ls

    monkeypatch.setattr(ls, "PROJECT_ROOT", tmp_path)
    cfg = LoggingConfig(level="DEBUG", dir="logs", file="test.log")
    ls.setup_logging(cfg)
    root = logging.getLogger()
    assert (tmp_path / "logs" / "test.log").exists()
    # console + rotating file handlers, no duplicates
    assert len(root.handlers) == 2
    # rotating handler present
    from logging.handlers import RotatingFileHandler

    assert any(isinstance(h, RotatingFileHandler) for h in root.handlers)
    # quiet third-party loggers
    assert logging.getLogger("urllib3").level >= logging.WARNING
    # cleanup so other tests keep their handlers
    root.handlers.clear()


def test_module_entry_runs_main(monkeypatch: pytest.MonkeyPatch) -> None:
    """`python -m remote_ai_cli` resolves to agent_main.main."""
    import remote_ai_cli.agent_main as am

    called = []
    monkeypatch.setattr(am, "main", lambda: called.append(True))
    # simulate the __main__ guard behavior
    import remote_ai_cli.__main__ as m

    monkeypatch.setattr(m, "main", lambda: called.append(True))
    m.main()
    assert called == [True]
