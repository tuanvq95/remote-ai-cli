"""Spike 2: interrupt a running Claude turn via stream-json input protocol.

Protocol discovered by spike2b probe:
  With --input-format stream-json, the CLI ignores the positional prompt and
  waits for user messages on stdin as JSON lines:
    {"type":"user","message":{"role":"user","content":[{"type":"text","text":"..."}]}}

Test plan:
1. Spawn CLI with --input-format stream-json --output-format stream-json --verbose
2. Send a slow task as a user message on stdin.
3. Once assistant activity is seen (>6s), send:
    {"type":"control_request","request_id":"i1","request":{"subtype":"interrupt"}}
4. Check the result event: did the turn stop early / report interruption?

Run:  .venv/Scripts/python.exe spike2_interrupt.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

CLAUDE_EXE = os.path.expandvars(
    r"%APPDATA%\npm\node_modules\@anthropic-ai\claude-code\bin\claude.exe"
)
if not os.path.exists(CLAUDE_EXE):  # non-Windows fallback
    CLAUDE_EXE = "claude"

SLOW_PROMPT = (
    "Count from 1 to 60. For each number write one short sentence. "
    "Take your time with each one."
)


def user_msg(text: str) -> dict:
    return {
        "type": "user",
        "message": {"role": "user", "content": [{"type": "text", "text": text}]},
    }


def main() -> None:
    # Binary pipes throughout: avoids Windows text-mode line-ending translation
    # which previously split our JSON messages mid-write.
    proc = subprocess.Popen(
        [
            CLAUDE_EXE,
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--verbose",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert proc.stdin and proc.stdout

    events: list[dict] = []
    interrupted_sent = False
    start = time.monotonic()
    stop = threading.Event()

    def send(obj: dict) -> None:
        assert proc.stdin
        proc.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
        proc.stdin.flush()

    def reader() -> None:
        nonlocal interrupted_sent
        assert proc.stdout
        buf = b""
        while not stop.is_set():
            chunk = proc.stdout.read1(4096)
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                line = line.decode("utf-8", "replace").strip()
                if not line.startswith("{"):
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                events.append(ev)
                t, st = ev.get("type"), ev.get("subtype", "")
                elapsed = time.monotonic() - start
                print(f"[{elapsed:6.1f}s] {t}/{st}", flush=True)
                if (
                    not interrupted_sent
                    and elapsed > 6
                    and t == "assistant"
                ):
                    interrupted_sent = True
                    print(f"[{elapsed:6.1f}s] >>> sending interrupt", flush=True)
                    send(
                        {
                            "type": "control_request",
                            "request_id": "interrupt-1",
                            "request": {"subtype": "interrupt"},
                        }
                    )

    th = threading.Thread(target=reader, daemon=True)
    th.start()

    # Wait for init, then submit the slow task
    time.sleep(8)
    if proc.poll() is not None:
        print("CLI exited early with code", proc.poll())
        sys.exit(2)
    print(">>> sending slow prompt via stdin", flush=True)
    send(user_msg(SLOW_PROMPT))

    th.join(timeout=90)
    stop.set()
    proc.terminate()

    final = [e for e in events if e.get("type") == "result"]
    print("\n--- SUMMARY ---")
    print(f"interrupt sent: {interrupted_sent}")
    if final:
        r = final[0]
        print(
            f"result: is_error={r.get('is_error')} subtype={r.get('subtype')} "
            f"num_turns={r.get('num_turns')} terminal_reason={r.get('terminal_reason')}"
        )
        print(f"result text (200): {(r.get('result') or '')[:200]}")
    else:
        print("NO result event received")
    # exit 0 if we at least got structured events; verdict is in the summary
    sys.exit(0 if events else 1)


if __name__ == "__main__":
    main()