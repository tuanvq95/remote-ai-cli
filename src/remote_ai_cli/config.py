"""Configuration loading: config.yaml + .env, validated with pydantic."""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class HostConfig(BaseModel):
    id: str
    name: str = "unnamed-host"
    heartbeat_interval_seconds: int = Field(default=30, ge=5)


class PollingConfig(BaseModel):
    command_interval_seconds: int = Field(default=5, ge=1)
    output_flush_interval_seconds: int = Field(default=10, ge=1)
    max_rows_per_flush: int = Field(default=50, ge=1)
    max_chunk_chars: int = Field(default=8000, ge=100, le=45000)


class LoggingConfig(BaseModel):
    level: str = "INFO"
    dir: str = "logs"
    file: str = "agent.log"
    max_bytes: int = 5_242_880
    backup_count: int = 5


class ClaudeConfig(BaseModel):
    """Claude provider adapter settings (M06)."""

    enabled: bool = True
    # Empty = auto-detect (npm global install path, then PATH).
    exe: str = ""
    # Permission handling: "" lets the CLI decide; e.g. "acceptEdits", "plan",
    # "dontAsk" avoid hangs when nobody is watching the remote machine.
    permission_mode: str = ""
    # Restrict tools, e.g. ["Read", "Grep", "Bash(git:*)"]. Empty = CLI default.
    allowed_tools: list[str] = Field(default_factory=list)
    startup_timeout_seconds: float = Field(default=15.0, ge=2.0)


class CodexConfig(BaseModel):
    """Codex provider adapter settings (M07 — codex app-server JSON-RPC)."""

    enabled: bool = True
    # Empty = auto-detect (npm global install shim, then PATH).
    exe: str = ""
    # thread/start approvalPolicy: "never" (unattended) | "on-request" (ask us
    # mid-turn, wired to the M11 approval workflow) | "untrusted".
    approval_policy: str = "never"
    # thread/start sandbox: "read-only" | "workspace-write" | "danger-full-access".
    sandbox: str = "workspace-write"
    model: str = ""
    startup_timeout_seconds: float = Field(default=20.0, ge=2.0)
    # How long a mid-turn provider approval may stay unanswered before auto-deny.
    approval_timeout_seconds: float = Field(default=300.0, ge=5.0)


class AgentConfig(BaseModel):
    command_ttl_seconds: int = Field(default=300, ge=10)
    max_sessions: int = Field(default=10, ge=1)
    # M10 retention: synced events + OUTPUT sheet rows older than this are
    # purged (SQLite daily, sheet rows lazily on flush). 0 = keep forever.
    output_retention_days: int = Field(default=7, ge=0)
    # When non-empty, session working dirs must live under one of these roots
    # (whitelist hardening, E2E-15). Empty = accept any absolute path.
    project_root_dirs: list[str] = Field(default_factory=list)
    # M11: commands that must wait for an explicit APPROVE/DENY before running.
    approve_actions: list[str] = Field(default_factory=list)
    approval_timeout_seconds: int = Field(default=600, ge=10)
    approval_poll_interval_seconds: int = Field(default=5, ge=1)
    claude: ClaudeConfig = Field(default_factory=ClaudeConfig)
    codex: CodexConfig = Field(default_factory=CodexConfig)


class AppConfig(BaseModel):
    host: HostConfig
    polling: PollingConfig
    logging: LoggingConfig
    agent: AgentConfig
    # Secrets from environment (not from config.yaml)
    spreadsheet_id: str
    credentials_path: str


def load_config(config_path: Path | None = None) -> AppConfig:
    """Load config.yaml + .env into a validated AppConfig."""
    load_dotenv(PROJECT_ROOT / ".env")

    path = config_path or PROJECT_ROOT / "config.yaml"
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")

    with path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    spreadsheet_id = os.environ.get("RAI_SPREADSHEET_ID", "")
    credentials_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")
    if not spreadsheet_id:
        raise ValueError("RAI_SPREADSHEET_ID is not set. Copy .env.example to .env and fill it in.")
    if not credentials_path:
        raise ValueError(
            "GOOGLE_APPLICATION_CREDENTIALS is not set. Copy .env.example to .env and fill it in."
        )
    if not Path(credentials_path).exists():
        raise FileNotFoundError(f"Credentials file not found: {credentials_path}")

    return AppConfig(
        **raw,
        spreadsheet_id=spreadsheet_id,
        credentials_path=credentials_path,
    )
