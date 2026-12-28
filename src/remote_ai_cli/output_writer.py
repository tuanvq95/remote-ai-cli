"""OutputWriter: buffered, batched output sync to the OUTPUT sheet.

Terminal output is buffered in memory with a local sequence number per host,
chunked to <= max_chunk_chars, and flushed in a single batch append every
flush_interval. On failure the buffer is kept and retried on the next flush,
so no events are lost while Sheets is unavailable (E2E-13, M12).
"""

from __future__ import annotations

import itertools
import logging
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime

from remote_ai_cli.sheets_client import SheetsClient

logger = logging.getLogger(__name__)


@dataclass
class OutputEvent:
    seq: int
    host_id: str
    session_id: str
    stream: str  # stdout | stderr | system
    chunk: str
    ts: str


class OutputWriter:
    def __init__(
        self,
        client: SheetsClient,
        host_id: str,
        max_chunk_chars: int = 8000,
    ) -> None:
        self._client = client
        self._host_id = host_id
        self._max_chunk = max_chunk_chars
        self._seq = itertools.count(1)
        self._buffer: list[OutputEvent] = []
        self._lock = threading.Lock()

    def write(self, session_id: str, stream: str, text: str) -> None:
        """Buffer output text (may be called from terminal reader threads)."""
        if not text:
            return
        # Split oversized text into chunks at the buffer level
        for i in range(0, len(text), self._max_chunk):
            piece = text[i : i + self._max_chunk]
            event = OutputEvent(
                seq=next(self._seq),
                host_id=self._host_id,
                session_id=session_id,
                stream=stream,
                chunk=piece,
                ts=datetime.now(UTC).isoformat(),
            )
            with self._lock:
                self._buffer.append(event)

    def flush(self) -> int:
        """Flush buffered events to Sheets in one append call.

        Returns number of rows written. On failure keeps the buffer for retry.
        """
        with self._lock:
            if not self._buffer:
                return 0
            batch = self._buffer
        rows = [
            [
                f"{e.host_id}:{e.seq}",
                e.seq,
                e.host_id,
                e.session_id,
                e.stream,
                e.chunk,
                e.ts,
                "TRUE",
            ]
            for e in batch
        ]
        try:
            self._client.append_rows("OUTPUT", rows)
        except Exception as exc:
            logger.warning("Output flush failed (%d rows kept for retry): %s", len(rows), exc)
            return 0
        with self._lock:
            # Only drop what we actually sent (new writes may have arrived)
            sent_ids = {id(e) for e in batch}
            self._buffer = [e for e in self._buffer if id(e) not in sent_ids]
        logger.debug("Flushed %d output rows", len(rows))
        return len(rows)

    def pending_count(self) -> int:
        with self._lock:
            return len(self._buffer)

    def iter_buffer(self) -> Iterator[OutputEvent]:
        with self._lock:
            yield from self._buffer
