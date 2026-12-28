"""Tests for OutputWriter buffering + batch flush behavior."""

from remote_ai_cli.output_writer import OutputWriter


class FakeClient:
    def __init__(self, fail_first: int = 0) -> None:
        self.appends: list[list[list[object]]] = []
        self.fail_first = fail_first

    def append_rows(self, sheet: str, rows: list[list[object]], **kwargs: object) -> None:
        if self.fail_first > 0:
            self.fail_first -= 1
            raise RuntimeError("simulated 429")
        self.appends.append(rows)


def test_write_buffers_without_immediate_flush() -> None:
    client = FakeClient()
    w = OutputWriter(client, host_id="h1")  # type: ignore[arg-type]
    w.write("s1", "stdout", "hello")
    assert client.appends == []
    assert w.pending_count() == 1


def test_flush_appends_one_batch_with_sequential_ids() -> None:
    client = FakeClient()
    w = OutputWriter(client, host_id="h1")  # type: ignore[arg-type]
    w.write("s1", "stdout", "a")
    w.write("s1", "stderr", "b")
    n = w.flush()
    assert n == 2
    assert len(client.appends) == 1  # single batch call
    rows = client.appends[0]
    assert rows[0][0] == "h1:1"
    assert rows[1][0] == "h1:2"
    assert w.pending_count() == 0


def test_flush_failure_keeps_buffer_for_retry() -> None:
    client = FakeClient(fail_first=1)
    w = OutputWriter(client, host_id="h1")  # type: ignore[arg-type]
    w.write("s1", "stdout", "important")
    assert w.flush() == 0  # failed
    assert w.pending_count() == 1  # kept
    assert w.flush() == 1  # retried ok
    assert w.pending_count() == 0


def test_oversized_text_is_chunked() -> None:
    client = FakeClient()
    w = OutputWriter(client, host_id="h1", max_chunk_chars=10)  # type: ignore[arg-type]
    w.write("s1", "stdout", "x" * 25)
    assert w.pending_count() == 3
    w.flush()
    rows = client.appends[0]
    assert [len(str(r[5])) for r in rows] == [10, 10, 5]


def test_flush_empty_is_noop() -> None:
    client = FakeClient()
    w = OutputWriter(client, host_id="h1")  # type: ignore[arg-type]
    assert w.flush() == 0
    assert client.appends == []
