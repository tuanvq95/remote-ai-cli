"""Tests for config loading."""

from pathlib import Path

import pytest

from remote_ai_cli.config import load_config


def test_load_config_from_repo(monkeypatch, tmp_path: Path) -> None:
    # Provide env + a minimal config file
    creds = tmp_path / "sa.json"
    creds.write_text("{}")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(creds))
    monkeypatch.setenv("RAI_SPREADSHEET_ID", "test-sheet-id")

    cfg = load_config()
    assert cfg.host.id == "host-a1"
    assert cfg.polling.command_interval_seconds == 5
    assert cfg.spreadsheet_id == "test-sheet-id"
    assert cfg.agent.command_ttl_seconds == 300


def test_missing_connection_config_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """No Web App URL and no legacy spreadsheet id: nothing to connect to."""
    monkeypatch.delenv("RAI_WEBAPP_URL", raising=False)
    monkeypatch.delenv("RAI_SPREADSHEET_ID", raising=False)
    with pytest.raises(ValueError, match="RAI_WEBAPP_URL"):
        load_config()


def test_webapp_url_without_token_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAI_WEBAPP_URL", "https://script.google.com/macros/s/x/exec")
    monkeypatch.delenv("RAI_AGENT_TOKEN", raising=False)
    with pytest.raises(ValueError, match="RAI_AGENT_TOKEN"):
        load_config()


def test_webapp_url_mode_needs_no_google_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """v3.0: the Apps Script transport replaces the Sheets API entirely."""
    monkeypatch.setenv("RAI_WEBAPP_URL", "https://script.google.com/macros/s/x/exec")
    monkeypatch.setenv("RAI_AGENT_TOKEN", "tok")
    monkeypatch.delenv("RAI_SPREADSHEET_ID", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    cfg = load_config()
    assert cfg.apps_script.url.endswith("/exec")
    assert cfg.spreadsheet_id == ""


def test_missing_credentials_file_raises(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(tmp_path / "nope.json"))
    monkeypatch.setenv("RAI_SPREADSHEET_ID", "x")
    with pytest.raises(FileNotFoundError):
        load_config()
