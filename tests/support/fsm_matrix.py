"""Structural coverage recorder for finite state machine matrix tests.

The recorder is deliberately independent of pytest so the same data contract can
be documented and validated in isolation. Tests drive the real production
guard/action, then call :meth:`MatrixRecorder.record` to describe what was
exercised. A session-scoped fixture writes one JSON shard per pytest process so
the split runner can aggregate coverage without shared mutable state.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT_DIR = REPO_ROOT / "temp" / "fsm-coverage"

DIMENSIONS = ("states", "transitions", "pairs", "events")


def states(values: Iterable[str]) -> list[str]:
    """Return the state universe as a stable list."""
    return list(dict.fromkeys(str(value) for value in values))


def pairs(values: Iterable[str]) -> list[tuple[str, str]]:
    """Return S x S, including self loops."""
    universe = states(values)
    return [(frm, to) for frm in universe for to in universe]


def triples(values: Iterable[str]) -> list[tuple[str, str, str]]:
    """Return S x S x S, including self loops."""
    universe = states(values)
    return [(previous, frm, to) for previous in universe for frm in universe for to in universe]


def _key(fsm: str, lane: str | None) -> str:
    return fsm if not lane else f"{fsm}[{lane}]"


@dataclass
class _Coverage:
    states: set[str] = field(default_factory=set)
    transitions: set[tuple[str, str]] = field(default_factory=set)
    pairs: set[tuple[str, str, str]] = field(default_factory=set)
    events: set[tuple[str, str, str]] = field(default_factory=set)


class MatrixRecorder:
    """Collect exercised states/transitions/pairs/events and write a JSON shard."""

    def __init__(self) -> None:
        self._data: dict[str, _Coverage] = {}

    def record_state(self, fsm: str, state: str, *, lane: str | None = None) -> None:
        """Record a state being observed even when no event leaves it."""
        self._data.setdefault(_key(fsm, lane), _Coverage()).states.add(str(state))

    def record(
        self,
        fsm: str,
        frm: str,
        to: str,
        *,
        event: str | None = None,
        previous: str | None = None,
        lane: str | None = None,
        accepted: bool = True,
    ) -> None:
        """Record one driven step.

        ``previous`` enables two-step (pair) coverage. ``event`` enables event
        matrix coverage. ``accepted=False`` is still recorded: rejected/no-op
        edges are part of the matrix, not a reason to skip the assertion.
        """
        del accepted  # recorded implicitly by the call being present
        coverage = self._data.setdefault(_key(fsm, lane), _Coverage())
        frm_s, to_s = str(frm), str(to)
        coverage.states.add(to_s)
        coverage.transitions.add((frm_s, to_s))
        if previous is not None:
            coverage.pairs.add((str(previous), frm_s, to_s))
        if event is not None:
            coverage.events.add((frm_s, str(event), to_s))

    def assert_covered(
        self,
        fsm: str,
        *,
        expected_states: Iterable[str] | None = None,
        expected_transitions: Iterable[tuple[str, str]] | None = None,
        expected_pairs: Iterable[tuple[str, str, str]] | None = None,
        expected_events: Iterable[tuple[str, str, str]] | None = None,
        lane: str | None = None,
    ) -> None:
        """Fail when any expected state/edge/path was not driven."""
        coverage = self._data[_key(fsm, lane)]
        expectations = (
            ("states", expected_states, coverage.states),
            ("transitions", expected_transitions, coverage.transitions),
            ("pairs", expected_pairs, coverage.pairs),
            ("events", expected_events, coverage.events),
        )
        for dimension, expected, actual in expectations:
            if expected is None:
                continue
            missing = [item for item in expected if item not in actual]
            assert not missing, f"{fsm} {dimension} missing coverage: {missing}"

    def as_json(self, *, side: str, shard: str | None = None) -> dict:
        """Return the shard payload using the FSM coverage data contract."""
        fsms: dict[str, dict] = {}
        for name, coverage in self._data.items():
            fsms[name] = {
                "states": {"covered": len(coverage.states)},
                "transitions": {"covered": len(coverage.transitions)},
                "pairs": {"covered": len(coverage.pairs)},
                "events": {"covered": len(coverage.events)},
            }
        return {
            "schema": 1,
            "side": side,
            "shard": shard or f"pid-{os.getpid()}",
            "fsms": fsms,
        }

    def write_shard(
        self,
        *,
        side: str = "backend",
        output_dir: Path | None = None,
        shard: str | None = None,
    ) -> Path | None:
        """Write one shard; return ``None`` when no matrix was recorded."""
        if not self._data:
            return None
        target_dir = Path(
            output_dir or os.environ.get("FSM_COVERAGE_OUTPUT_DIR") or DEFAULT_OUTPUT_DIR
        )
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{side}-{shard or f'pid-{os.getpid()}'}.json"
        target.write_text(
            json.dumps(self.as_json(side=side, shard=shard), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return target
