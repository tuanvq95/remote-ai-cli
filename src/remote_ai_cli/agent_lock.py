"""One agent per data folder, and a sure way to tell whether it is running.

The lock is a byte of a file that Windows frees when the process ends, however
it ends, so it never goes stale like a PID file.
"""

from __future__ import annotations

import msvcrt
import os
import time
from pathlib import Path


class AgentLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._fd: int | None = None

    def acquire(self, wait_seconds: float = 0.0) -> bool:
        """False when another process holds it."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT)
        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    return False
                time.sleep(0.1)
            else:
                self._fd = fd
                return True

    def release(self) -> None:
        if self._fd is not None:
            os.close(self._fd)  # frees the byte as well
            self._fd = None


def is_held(path: Path) -> bool:
    lock = AgentLock(path)
    if not lock.acquire():
        return True
    lock.release()
    return False
