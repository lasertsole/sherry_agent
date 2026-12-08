"""Business invariants of the high-risk keyword/ledger guard defaults.

The guard is substring-matched case-insensitively, so an over-short keyword would
match nearly every call. These tests lock the length bounds, the integrity of the
built-in list, and the retention window that keeps a replay from re-running an
irreversible call.
"""

import pytest

from config.features.agent_side.high_risk_guard import HIGH_RISK_GUARD

pytestmark = [pytest.mark.unit]


def test_keyword_length_bounds_are_ordered_and_three_chars_minimum():
    """The lower bound rejects near-universal substrings and stays below the upper bound."""
    minimum = HIGH_RISK_GUARD["min_keyword_chars"]
    maximum = HIGH_RISK_GUARD["max_keyword_chars"]
    assert minimum >= 3
    assert maximum > minimum


def test_every_builtin_keyword_respects_the_length_bounds():
    """No shipped keyword may be too short to be meaningful or too long to match."""
    keywords = HIGH_RISK_GUARD["builtin_keywords"]
    minimum = HIGH_RISK_GUARD["min_keyword_chars"]
    maximum = HIGH_RISK_GUARD["max_keyword_chars"]
    assert all(minimum <= len(keyword) <= maximum for keyword in keywords)


def test_builtin_keywords_are_unique_and_whitespace_free():
    """Duplicate or padded entries would make the small built-in list misleading."""
    keywords = HIGH_RISK_GUARD["builtin_keywords"]
    assert keywords
    assert len(keywords) == len(set(keywords))
    assert all(keyword and keyword == keyword.strip() for keyword in keywords)


def test_retention_window_is_positive():
    """Ledger rows must live long enough for a verification re-run to be rejected."""
    assert HIGH_RISK_GUARD["retention_hours"] > 0


def test_builtin_list_covers_both_credential_and_destructive_operations():
    """The deliberately small list still spans the two dangers it exists for."""
    keywords = set(HIGH_RISK_GUARD["builtin_keywords"])
    assert {"银行卡", "password", "api_key"} <= keywords
    assert {"rm -rf", "git push --force", "DROP TABLE"} <= keywords
