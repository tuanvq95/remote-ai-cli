"""Spike 3: drive the real CodexProvider adapter against codex app-server.

Verifies the M07 adapter end-to-end without the Sheets layer:
start -> (thread created) -> send_prompt -> events -> interrupt.
Requires codex login only for turn/start (model call); handshake and
thread/start work without auth.

Run: .venv/Scripts/python.exe -u spike3_adapter_smoke.py
"""

from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))

from remote_ai_cli.providers.base import ProviderEvent, ProviderStatus  # noqa: E402
from remote_ai_cli.providers.codex_provider import CodexProvider  # noqa: E402


def main() -> None:
    provider = CodexProvider(startup_timeout=25.0)
    events: list[ProviderEvent] = []

    def cb(handle, event):  # noqa: ANN001
        tag = "EVENT"
        print(f"[{tag}] kind={event.kind} status={handle.status} :: {event.text[:160]}")
        events.append(event)

    print("[spike] start session...")
    handle = provider.start("sess-1", os.getcwd())
    print(f"[spike] status={handle.status} thread={handle.provider_session_id} err={handle.last_error}")
    if handle.status == ProviderStatus.ERROR:
        sys.exit(f"start failed: {handle.last_error}")
    provider.on_event(handle, cb)

    print("[spike] send prompt (needs codex auth)...")
    provider.send_prompt(handle, "Reply with exactly: PONG. Do not use any tools.")

    # Wait up to 60s for the turn result.
    deadline = time.time() + 60
    while time.time() < deadline:
        if any(e.is_result for e in events):
            break
        time.sleep(0.5)
    results = [e for e in events if e.is_result]
    if results:
        print(f"[spike] RESULT ok={not results[0].is_error} text={results[0].text[:200]!r}")
        print(f"[spike] final status={handle.status}")
    else:
        print("[spike] no result within 60s (auth missing? check above events)")

    print("[spike] interrupt (should be no-op when idle)...")
    provider.interrupt(handle)

    print("[spike] close...")
    provider.close(handle)
    print("[spike] done — events:", len(events))


if __name__ == "__main__":
    main()