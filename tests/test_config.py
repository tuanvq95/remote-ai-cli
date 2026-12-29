"""Tests for config loading."""

import pytest

from remote_ai_cli.config import load_config


def test_load_config_from_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAI_WEBAPP_URL", "https://script.google.com/macros/s/x/exec")
    monkeypatch.setenv("RAI_AGENT_TOKEN", "tok")
    cfg = load_config()
    assert cfg.host.id
    assert cfg.agent.command_ttl_seconds == 300
    assert cfg.apps_script.url.endswith("/exec")


@pytest.mark.parametrize("missing", ["RAI_WEBAPP_URL", "RAI_AGENT_TOKEN"])
def test_missing_connection_config_raises(monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    monkeypatch.setenv("RAI_WEBAPP_URL", "https://script.google.com/macros/s/x/exec")
    monkeypatch.setenv("RAI_AGENT_TOKEN", "tok")
    monkeypatch.setenv(missing, "")  # empty, not unset: a local .env must not fill it
    with pytest.raises(ValueError, match=missing):
        load_config()
