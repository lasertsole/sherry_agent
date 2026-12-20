"""P1-4: the curator cycle binds ``component=curator`` and a per-cycle ``run_id``.

The curator owns a daemon thread with no session semantics; its logs used to
have zero identity. One ``run_id`` per cycle joins all logs a review emits.
"""

from __future__ import annotations

from typing import Any

from loguru import logger

import context_engine.curator as curator

# ``_run_curator_cycle`` is defined in the package ``__init__`` and resolves
# ``maybe_run_curator`` from that same module namespace, so monkeypatching the
# package attribute is sufficient.


def test_curator_cycle_logs_carry_component_and_run_id(monkeypatch):
    captured: list[dict[str, Any]] = []

    def _sink(message):
        captured.append(message.record)

    def fake_maybe_run(*, idle_for_seconds=None):
        logger.info("curator review inside scope")
        return None

    monkeypatch.setattr(curator, "maybe_run_curator", fake_maybe_run)

    sink_id = logger.add(_sink, level="DEBUG", format="{message}")
    try:
        curator._run_curator_cycle()
    finally:
        logger.remove(sink_id)

    lines = [r for r in captured if r["message"] == "curator review inside scope"]
    assert lines, "curator review log not captured"
    extra = lines[-1]["extra"]
    assert extra["component"] == "curator"
    assert extra["run_id"], "run_id missing"


def test_each_cycle_gets_a_fresh_run_id(monkeypatch):
    captured: list[dict[str, Any]] = []

    def _sink(message):
        captured.append(message.record)

    def fake_maybe_run(*, idle_for_seconds=None):
        logger.debug("cycle mark")
        return None

    monkeypatch.setattr(curator, "maybe_run_curator", fake_maybe_run)
    sink_id = logger.add(_sink, level="DEBUG", format="{message}")
    try:
        curator._run_curator_cycle()
        curator._run_curator_cycle()
    finally:
        logger.remove(sink_id)

    marks = [r for r in captured if r["message"] == "cycle mark"]
    assert len(marks) == 2
    ids = [m["extra"]["run_id"] for m in marks]
    assert ids[0] != ids[1], "run_id should be minted fresh per cycle"
