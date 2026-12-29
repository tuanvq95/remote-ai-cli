"""Child-process helpers shared by the CLI provider adapters."""

from __future__ import annotations

import os
import subprocess
import threading
from typing import IO

_TAIL_BYTES = 2000


def stop_process(proc: subprocess.Popen[bytes]) -> None:
    """Stop a CLI and everything it started. npm shims (.cmd) run the real
    program as a child, which terminate() alone would leave running."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, check=False
        )
    else:
        proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


class StderrTail:
    """Drains stderr for the life of the process and keeps the last bytes.
    An unread pipe fills up and then blocks the CLI forever."""

    def __init__(self, stream: IO[bytes]) -> None:
        self._stream = stream
        self._tail = b""
        self._thread = threading.Thread(target=self._drain, daemon=True)
        self._thread.start()

    def _drain(self) -> None:
        read1 = getattr(self._stream, "read1", None) or self._stream.read
        try:
            while chunk := read1(4096):
                self._tail = (self._tail + chunk)[-_TAIL_BYTES:]
        except (OSError, ValueError):
            pass  # pipe closed with the process

    def text(self) -> str:
        """Call after the process exited."""
        self._thread.join(timeout=1)
        return self._tail.decode("utf-8", "replace").strip()
