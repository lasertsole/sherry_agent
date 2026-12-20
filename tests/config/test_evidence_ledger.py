"""Business invariants of the evidence-ledger taxonomy and retention policy.

The always-on recorder needs a usable command taxonomy and bounded SQLite growth,
and the explicit purge hooks keep session deletion and boot sweeps from leaking
verification evidence.
"""

import pytest

from config.features.agent_side.evidence_ledger import EVIDENCE_LEDGER

pytestmark = [pytest.mark.unit]

_EXPECTED_CATEGORIES = frozenset({"test", "lint", "build", "typecheck", "format"})
_RETENTION_LIMITS = (
    EVIDENCE_LEDGER["max_age_days"],
    EVIDENCE_LEDGER["max_events_per_session"],
    EVIDENCE_LEDGER["max_total_events"],
    EVIDENCE_LEDGER["changed_paths_limit"],
)


def test_taxonomy_covers_all_categories():
    """The shipped taxonomy must include every category the recorder looks up."""
    assert _EXPECTED_CATEGORIES <= set(EVIDENCE_LEDGER["verify_commands"])


def test_every_category_has_nonempty_unique_commands():
    """An empty list would make a category unmatchable; duplicates add no coverage."""
    taxonomy = EVIDENCE_LEDGER["verify_commands"]
    assert taxonomy
    for commands in taxonomy.values():
        assert commands
        assert all(command and command.strip() for command in commands)
        assert len(commands) == len(set(commands))


def test_retention_limits_are_positive():
    """Zero in any pruning layer would erase evidence immediately on append."""
    assert all(limit > 0 for limit in _RETENTION_LIMITS)


def test_session_cap_does_not_exceed_the_global_cap():
    """A per-session limit above the total limit would never be reached."""
    assert EVIDENCE_LEDGER["max_events_per_session"] <= EVIDENCE_LEDGER["max_total_events"]


def test_pruning_and_purge_hooks_are_enabled_by_default():
    """All three retention paths must be live so the ledger stays bounded."""
    assert EVIDENCE_LEDGER["pruning_enabled"] is True
    assert EVIDENCE_LEDGER["purge_on_session_delete"] is True
    assert EVIDENCE_LEDGER["purge_on_boot_sweep"] is True
