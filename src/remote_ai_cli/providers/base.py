"""Provider interface (M06): one abstraction over Claude/Codex CLI backends.

Design notes (from spikes/s3-claude-headless/SPIKE_REPORT.md):
- Claude adapter uses headless mode + stream-json, NOT ANSI parsing.
- Each provider session wraps one long-lived CLI process speaking
  stream-json over binary pipes; prompts are queued and delivered serially.
- Interrupt is a control message on stdin, not process kill.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

MAX_REQUEST_CHARS = 3000  # of a request for approval


def clip(text: str, limit: int) -> str:
    """A cut is always announced: nobody may approve something unseen."""
    if len(text) <= limit:
        return text
    return f"{text[:limit]}… (đã cắt {len(text) - limit} ký tự)"


class ProviderStatus(StrEnum):
    """Session state, mapped from structured provider events (never ANSI)."""

    CREATING = "CREATING"
    IDLE = "IDLE"  # provider process alive, no turn running
    RUNNING = "RUNNING"  # a turn is executing
    # M11: a turn is executing but blocked on an approval decision.
    PENDING_APPROVAL = "PENDING_APPROVAL"
    ERROR = "ERROR"
    CLOSED = "CLOSED"


@dataclass(frozen=True)
class ProviderEvent:
    """Structured event extracted from provider output.

    kind: "text" (assistant text) | "tool" (one line per action taken)
          | "system" | "result" (turn finished) | "log"
          | "approval_request" (M11: provider asks permission to run something)
    """

    kind: str
    text: str
    is_result: bool = False
    is_error: bool = False
    provider_session_id: str | None = None
    # M11 approval workflow: set when kind == "approval_request".
    approval_id: str | None = None
    # "command" | "file_change" | "permissions" | "user_input" — what needs approval.
    approval_kind: str = ""
    # Machine-readable payload the manager must answer with resolve_approval().
    approval_payload: dict[str, object] | None = None


@dataclass
class ProviderSession:
    """Handle for one AI CLI session, independent of how it is implemented."""

    session_id: str
    provider: str
    cwd: str
    status: ProviderStatus = ProviderStatus.CREATING
    provider_session_id: str | None = None
    last_error: str = ""
    extra: dict[str, object] = field(default_factory=dict)


class SessionProvider(Protocol):
    """Backend contract. Implementations: ClaudeProvider (M06), CodexProvider (S6)."""

    name: str

    def start(
        self, session_id: str, cwd: str, resume: str | None = None, mode: str = ""
    ) -> ProviderSession:
        """Create (or lazily attach to) a provider session. Must not block long.

        `resume` is the persisted provider session id from a previous run;
        providers reattach to it when given (M12 / B8). `mode` overrides the
        configured permission mode (claude) or sandbox (codex) for /mode.
        """
        ...

    def send_prompt(self, session: ProviderSession, prompt: str) -> None:
        """Queue a prompt for the session. Returns immediately; the provider
        delivers it on its worker and emits events via the session callback."""
        ...

    def interrupt(self, session: ProviderSession) -> None:
        """Abort the running turn. No-op if idle."""
        ...

    def close(self, session: ProviderSession) -> None:
        """Terminate the underlying process and release resources."""
        ...

    def on_event(
        self,
        session: ProviderSession,
        callback: EventCallback,
    ) -> None:
        """Register the output callback for this session."""
        ...

    def resolve_approval(
        self,
        session: ProviderSession,
        approval_id: str,
        approve: bool,
    ) -> None:
        """Answer a pending provider approval request (M11).

        Providers that do not gate on approvals ignore this (default no-op
        pattern); Claude runs headless with a permission mode instead.
        """
        ...


EventCallback = Callable[[ProviderSession, ProviderEvent], None]
