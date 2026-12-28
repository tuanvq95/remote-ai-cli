"""Spike 3: Windows ConPTY via pywinpty - the M05 Terminal Manager foundation.

NOTE on pywinpty.read(): it does NOT block waiting for data - it returns
whatever is buffered (possibly ""). Polling loop with small sleep is the
correct read pattern. A blocking read would hang the agent thread.

Verifies:
1. Spawn with ConPTY, read stdout.
2. stdin write reaches the process (interactive test).
3. sendintr delivers Ctrl+C without killing the process.
4. terminate() kills only this process (isolation).

Run: .venv/Scripts/python.exe spike3_conpty.py
"""

from __future__ import annotations

import sys
import time

import winpty


def read_until(
    pty: winpty.PtyProcess, timeout: float, until: str | None = None
) -> str:
    """Read until `until` appears (if given) or timeout elapses.

    read() is non-blocking; a dead process makes it return "" immediately,
    so we must not busy-loop forever on EOF.
    """
    out = ""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            chunk = pty.read()
        except Exception:
            break
        if chunk:
            out += chunk
            if until and until in out:
                break
        elif not pty.isalive():
            break  # EOF: process exited, nothing more will come
        else:
            time.sleep(0.1)
    return out


def check(name: str, ok: bool) -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}", flush=True)


def main() -> None:
    print("=== 1. spawn + read ===", flush=True)
    pty = winpty.PtyProcess.spawn(
        ["powershell.exe", "-NoProfile", "-Command", "Write-Output 'HELLO_CONPTY'"],
        dimensions=(24, 80),
    )
    data = read_until(pty, 8, until="HELLO_CONPTY")
    check("stdout contains HELLO_CONPTY", "HELLO_CONPTY" in data)
    check("ANSI escapes present (must strip later)", "\x1b" in data)
    # wait() takes no timeout; poll isalive instead (read_all already drained)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and pty.isalive():
        time.sleep(0.2)
    check("process exited cleanly", not pty.isalive())
    print(f"      exitstatus={pty.exitstatus}", flush=True)

    print("\n=== 2. interactive stdin ===", flush=True)
    pty2 = winpty.PtyProcess.spawn(
        [
            "powershell.exe", "-NoProfile", "-Command",
            "$x = Read-Host 'INPUT'; Write-Output \"GOT:$x\"",
        ],
        dimensions=(24, 80),
    )
    read_until(pty2, 6, until="INPUT")  # wait for the prompt
    pty2.write("typed-input\r")
    data2 = read_until(pty2, 8, until="GOT:typed-input")
    check("GOT:typed-input echoed back", "GOT:typed-input" in data2)
    pty2.terminate()

    print("\n=== 3. Ctrl+C interrupt ===", flush=True)
    pty3 = winpty.PtyProcess.spawn(
        [
            "powershell.exe", "-NoProfile", "-Command",
            "try { Start-Sleep 120 } catch {}; Write-Output 'AFTER_INTR'",
        ],
        dimensions=(24, 80),
    )
    read_until(pty3, 4)
    pty3.sendintr()
    data3 = read_until(pty3, 6, until="AFTER_INTR")
    check("Ctrl+C produced output change", len(data3) > 0)
    print(f"      alive after intr: {pty3.isalive()}", flush=True)
    pty3.terminate()

    print("\n=== 4. isolation ===", flush=True)
    a = winpty.PtyProcess.spawn(
        ["powershell.exe", "-NoProfile", "-Command", "Start-Sleep 60"], dimensions=(24, 80)
    )
    b = winpty.PtyProcess.spawn(
        ["powershell.exe", "-NoProfile", "-Command", "Start-Sleep 60"], dimensions=(24, 80)
    )
    a.terminate()
    time.sleep(2)
    check("b unaffected by a.terminate()", b.isalive())
    b.terminate()
    time.sleep(1)

    print("\nSPIKE COMPLETE", flush=True)
    sys.exit(0)


if __name__ == "__main__":
    main()