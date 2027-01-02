"""Configuration loading: config.yaml + .env, validated with pydantic."""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field, model_validator

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class HostConfig(BaseModel):
    id: str
    name: str = "unnamed-host"
    heartbeat_interval_seconds: int = Field(default=30, ge=5)


class PollingConfig(BaseModel):
    output_flush_interval_seconds: int = Field(default=10, ge=1)
    max_rows_per_flush: int = Field(default=50, ge=1)
    max_chunk_chars: int = Field(default=8000, ge=100, le=45000)
    # S3-3 adaptive polling (main.md §4): a session running a turn needs fast
    # pickup; an idle host can wait longer. Seconds between sync calls.
    busy_interval_seconds: float = Field(default=4.0, ge=1.0)
    idle_interval_seconds: float = Field(default=25.0, ge=1.0)
    deep_idle_interval_seconds: float = Field(default=60.0, ge=1.0)
    # After this many idle seconds, switch to the deep-idle interval.
    deep_idle_after_seconds: float = Field(default=600.0, ge=30.0)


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
    # How long a permission request may stay unanswered before auto-deny.
    approval_timeout_seconds: float = Field(default=600.0, ge=5.0)


class CodexConfig(BaseModel):
    """Codex provider adapter settings (M07 — codex app-server JSON-RPC)."""

    enabled: bool = True
    # Empty = auto-detect (npm global install shim, then PATH).
    exe: str = ""
    # thread/start approvalPolicy: "never" (unattended) | "on-request" (ask us
    # mid-turn, wired to the M11 approval workflow) | "untrusted".
    approval_policy: str = "on-request"
    # thread/start sandbox: "read-only" | "workspace-write" | "danger-full-access".
    sandbox: str = "workspace-write"
    model: str = ""
    startup_timeout_seconds: float = Field(default=20.0, ge=2.0)
    # How long a mid-turn provider approval may stay unanswered before auto-deny.
    approval_timeout_seconds: float = Field(default=300.0, ge=5.0)


class ProjectConfig(BaseModel):
    """One whitelisted project, declared on the AI server (authoritative)."""

    project_id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = ""
    # Absolute working directory on the AI server.
    working_dir: str


class AgentConfig(BaseModel):
    # A command that waited longer than this is refused, not run late.
    command_ttl_seconds: int = Field(default=300, ge=10)
    max_sessions: int = Field(default=10, ge=1)
    # M10 retention: synced events + sheet history older than this are
    # purged (SQLite daily, sheet rows lazily on flush). 0 = keep forever.
    output_retention_days: int = Field(default=7, ge=0)
    # Whitelisted projects (S1-2): the only source of the project list.
    # Sheet rows and command payloads cannot add or enable one.
    projects: list[ProjectConfig] = Field(default_factory=list)
    # Extra hardening on top of the whitelist: when non-empty, session
    # working dirs must live under one of these roots (directory-aware, B6).
    project_root_dirs: list[str] = Field(default_factory=list)
    # M11: commands that must wait for an explicit APPROVE/DENY before running.
    approve_actions: list[str] = Field(default_factory=list)
    approval_timeout_seconds: int = Field(default=600, ge=10)
    approval_poll_interval_seconds: int = Field(default=5, ge=1)
    claude: ClaudeConfig = Field(default_factory=ClaudeConfig)
    codex: CodexConfig = Field(default_factory=CodexConfig)

    @model_validator(mode="after")
    def _validate_working_dirs(self) -> AgentConfig:
        """S1-3: every project working_dir must be absolute — empty roots
        silently accepted any path before."""
        for p in self.projects:
            if not os.path.isabs(p.working_dir):
                raise ValueError(
                    f"project {p.project_id!r}: working_dir must be absolute, got {p.working_dir!r}"
                )
        return self


class AppsScriptConfig(BaseModel):
    """Apps Script Web App connection (v3.0 architecture)."""

    # Web app URL (Deploy > Web app), from RAI_WEBAPP_URL.
    url: str = ""
    request_timeout_seconds: float = Field(default=30.0, ge=5.0)
    max_retries: int = Field(default=3, ge=1, le=10)


class AppConfig(BaseModel):
    host: HostConfig
    polling: PollingConfig
    logging: LoggingConfig
    agent: AgentConfig
    apps_script: AppsScriptConfig = Field(default_factory=AppsScriptConfig)


def load_config(config_path: Path | None = None) -> AppConfig:
    """Load config.yaml + .env into a validated AppConfig.

    RAI_WEBAPP_URL + RAI_AGENT_TOKEN configure the Apps Script Web App
    transport; no Google credentials are needed.
    """
    load_dotenv(PROJECT_ROOT / ".env")

    path = config_path or PROJECT_ROOT / "config.yaml"
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")

    with path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    webapp_url = os.environ.get("RAI_WEBAPP_URL", "")
    if not webapp_url:
        raise ValueError("RAI_WEBAPP_URL is not set. Copy .env.example to .env and fill it in.")
    if not os.environ.get("RAI_AGENT_TOKEN", ""):
        raise ValueError("RAI_AGENT_TOKEN is not set (required with RAI_WEBAPP_URL).")

    # Merge the env-provided URL into the config.yaml apps_script section
    # (the token never lands in config.yaml).
    raw = dict(raw)
    apps_section = dict(raw.get("apps_script") or {})
    apps_section["url"] = webapp_url
    raw["apps_script"] = apps_section

    return AppConfig(**raw)
