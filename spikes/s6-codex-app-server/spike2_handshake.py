"""Spike 2: Codex app-server — initialize handshake over stdio (M07).

Schema evidence: codex app-server generate-json-schema (0.180.0).
Wire format: newline-delimited JSON-RPC 2.0 (id + method + params).

Phases:
1. initialize {clientInfo} -> wait response
2. initialized notification
3. thread/start {cwd, approvalPolicy:"never", sandbox:"read-only"} -> thread id
   (no model call => no auth needed if handshake works)

Run: .venv/Scripts/python.exe spike2_handshake.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time


def find_codex() -> str:
    if os.name == "nt":
        direct = os.path.expandvars(
            r"%APPDATA%\npm\node_modules\@openai\codex\node_modules\@openai\codex-win32-x64"
        )
        # npm shim is fine when using shell-less Popen with .cmd? -> use the cmd shim.
        shim = os.path.expandvars(r"%APPDATA%\npm\codex.cmd")
        if os.path.exists(shim):
            return shim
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
        shell=os.name == "nt",  # .cmd shim needs shell on Windows
    )
    assert proc.stdin and proc.stdout

    id_box = {"n": 0}

    def send(msg: dict) -> None:
        assert proc.stdin
        proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
        proc.stdin.flush()
        print(f"[->] {json.dumps(msg)[:200]}")

    stop = threading.Event()
    got_thread = threading.Event()

    def reader() -> None:
        assert proc.stdout
        while not stop.is_set():
            line = proc.stdout.readline()
            if not line:
                print("[spike] stdout closed")
                break
            text = line.decode("utf-8", "replace").strip()
            if not text:
                continue
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                print(f"[nonjson] {text[:200]}")
                continue
            print(f"[<-] {text[:400]}")
            if msg.get("id") == 1:
                send({"method": "notifications/initialized", "params": {}})
            if msg.get("id") == 2:
                got_thread.set()
            if msg.get("id") == 3:
                got_thread.set()

    t = threading.Thread(target=reader, daemon=True)
    t.start()

    send(
        {
            "id": 1,
            "method": "initialize",
            "params": {"clientInfo": {"name": "remote-ai-cli", "title": "RAI", "version": "0.1.0"}},
        }
    )
    time.sleep(1.5)
    send(
        {
            "id": 2,
            "method": "thread/start",
            "params": {
                "cwd": os.getcwd(),
                "approvalPolicy": "never",
                "sandbox": "read-only",
            },
        }
    )
    got_thread.wait(timeout=15)
    time.sleep(1)
    stop.set()
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        proc.kill()
    if proc.stderr:
        err = proc.stderr.read(4000).decode("utf-8", "replace").strip()
        if err:
            print(f"[stderr] {err}")
    print("[spike] done")


if __name__ == "__main__":
    main()