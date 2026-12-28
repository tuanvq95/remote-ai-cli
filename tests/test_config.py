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


def test_missing_spreadsheet_id_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RAI_SPREADSHEET_ID", raising=False)
    with pytest.raises(ValueError, match="RAI_SPREADSHEET_ID"):
        load_config()


def test_missing_credentials_file_raises(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(tmp_path / "nope.json"))
    monkeypatch.setenv("RAI_SPREADSHEET_ID", "x")
    with pytest.raises(FileNotFoundError):
        load_config()
