"""Spike: Codex app-server protocol discovery (M07 prerequisite).

Question: can we drive Codex with structured JSON-RPC over stdin/stdout
(like the Claude stream-json adapter), without a PTY?

Phase A (this script): launch `codex app-server`, run the initialize
handshake, print every raw line received so we can pin the real schema
before writing the adapter.

Run:  .venv/Scripts/python.exe spike1_protocol.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time

# Same lesson as the claude spike: call the real .cmd/.exe, not a shell alias.
def find_codex() -> str:
    if os.name == "nt":
        for cand in (
            os.path.expandvars(r"%APPDATA%\npm\codex.cmd"),
            os.path.expandvars(r"%APPDATA%\npm\codex.ps1"),
        ):
            if os.path.exists(cand):
                return cand
    found = shutil.which("codex")
    if found:
        return found
    sys.exit("codex CLI not found — npm install -g @openai/codex")


def main() -> None:
    exe = find_codex()
    print(f"[spike] exe: {exe}")
    proc = subprocess.Popen(
        [exe, "app-server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdin and proc.stdout

    stop = threading.Event()

    def reader() -> None:
        assert proc.stdout
        while not stop.is_set():
            line = proc.stdout.readline()
            if not line:
                break
            text = line.decode("utf-8", "replace").rstrip()
            print(f"[stdout] {text}")
            if "initialized" in text or "serverInfo" in text or "userAgent" in text:
                # Handshake answer observed — now try newConversation.
                send(
                    {
                        "method": "newConversation",
                        "request_id": 2,
                        "params": {},
                    }
                )

    def send(msg: dict) -> None:
        assert proc.stdin
        data = (json.dumps(msg) + "\n").encode("utf-8")
        proc.stdin.write(data)
        proc.stdin.flush()
        print(f"[stdin ] {msg}")

    t = threading.Thread(target=reader, daemon=True)
    t.start()

    # 1. initialize handshake (LSP-style)
    send(
        {
            "method": "initialize",
            "request_id": 1,
            "params": {"clientInfo": {"name": "rai-spike", "version": "0.1"}},
        }
    )
    # 2. notifications/initialized
    time.sleep(1.0)
    send({"method": "notifications/initialized", "params": {}})

    time.sleep(6)
    stop.set()
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        proc.kill()
    if proc.stderr:
        err = proc.stderr.read(4000).decode("utf-8", "replace")
        if err.strip():
            print(f"[stderr] {err.strip()}")
    print("[spike] done")


if __name__ == "__main__":
    main()