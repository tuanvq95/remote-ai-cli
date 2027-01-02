"""Fixtures shared by the contract tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from contract_env import Bridge, Env


@pytest.fixture
def bridge() -> Iterator[Bridge]:
    b = Bridge()
    yield b
    b.close()


@pytest.fixture
def env(tmp_path: Path, bridge: Bridge) -> Env:
    return Env(tmp_path, bridge)
