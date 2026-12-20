"""Fixtures for the recovery matrix: one recorder shard per pytest process."""

from __future__ import annotations

from collections.abc import Iterator

import pytest


@pytest.fixture(scope="session")
def recovery_recorder() -> Iterator[object]:
    """Record exercised recovery cells; write one shard at session end."""
    from tests.support.recovery_matrix import RecoveryRecorder

    recorder = RecoveryRecorder()
    yield recorder
    recorder.write_shard()
