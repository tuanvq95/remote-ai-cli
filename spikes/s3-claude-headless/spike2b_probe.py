"""Probe: minimal Popen with --input-format stream-json, keep stdin open, print raw output."""

import os
import subprocess
import sys
import time

CLAUDE_EXE = os.path.expandvars(
    r"%APPDATA%\npm\node_modules\@anthropic-ai\claude-code\bin\claude.exe"
)

args = [
    CLAUDE_EXE,
    "-p", "Say OK",
    "--input-format", "stream-json",
    "--output-format", "stream-json",
    "--verbose",
]
print("ARGS:", args, flush=True)
proc = subprocess.Popen(
    args,
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
)
deadline = time.monotonic() + 30
while time.monotonic() < deadline:
    line = proc.stdout.readline()  # type: ignore[union-attr]
    if not line:
        break
    print("STDOUT:", line.decode("utf-8", "replace")[:300], flush=True)
    if '"type":"result"' in line.decode("utf-8", "replace"):
        break

print("poll:", proc.poll(), flush=True)
proc.terminate()
err = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""  # type: ignore[union-attr]
print("STDERR:", err[:2000], flush=True)
sys.exit(0)