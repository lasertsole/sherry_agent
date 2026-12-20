"""Business invariants of the Anthropic prompt-cache feature registry.

The contract tests (``test_features_contracts.py``) already lock the field set
and default-value types. This file locks the *semantics* of the knobs: a TTL
outside Anthropic's two legal values, or a breakpoint budget above the API
limit, would turn every request into a 400 — the helpers deliberately clamp
those at import time.
"""

from __future__ import annotations

import importlib

import pytest

from config.features.agent_side import anthropic_cache

pytestmark = [pytest.mark.unit]

_ENV_KEYS = (
    "SHERRY_ANTHROPIC_CACHE",
    "SHERRY_ANTHROPIC_CACHE_TTL",
    "SHERRY_ANTHROPIC_CACHE_MAX_BREAKPOINTS",
)


@pytest.fixture()
def fresh_registry(monkeypatch: pytest.MonkeyPatch):
    """Reload the registry under a clean env, restoring it afterwards."""
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    module = importlib.reload(anthropic_cache)
    yield module
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    importlib.reload(anthropic_cache)


def test_default_ttl_is_one_of_anthropic_two_legal_values(fresh_registry):
    assert fresh_registry.ANTHROPIC_CACHE["ttl"] in {"short", "long"}


def test_breakpoint_budget_never_exceeds_anthropic_limit(fresh_registry):
    limit = fresh_registry._ANTHROPIC_BREAKPOINT_LIMIT
    assert limit == 4
    assert 0 <= fresh_registry.ANTHROPIC_CACHE["max_breakpoints"] <= limit


def test_breakpoints_helper_clamps_out_of_range_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SHERRY_ANTHROPIC_CACHE_MAX_BREAKPOINTS", "999")
    assert anthropic_cache._breakpoints("SHERRY_ANTHROPIC_CACHE_MAX_BREAKPOINTS") == 4
    monkeypatch.setenv("SHERRY_ANTHROPIC_CACHE_MAX_BREAKPOINTS", "-3")
    assert anthropic_cache._breakpoints("SHERRY_ANTHROPIC_CACHE_MAX_BREAKPOINTS") == 0
    monkeypatch.setenv("SHERRY_ANTHROPIC_CACHE_MAX_BREAKPOINTS", "not-an-int")
    assert anthropic_cache._breakpoints("SHERRY_ANTHROPIC_CACHE_MAX_BREAKPOINTS") == 4


def test_ttl_helper_rejects_illegal_values(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SHERRY_ANTHROPIC_CACHE_TTL", "forever")
    assert anthropic_cache._ttl("SHERRY_ANTHROPIC_CACHE_TTL", "short") == "short"
    monkeypatch.setenv("SHERRY_ANTHROPIC_CACHE_TTL", "long")
    assert anthropic_cache._ttl("SHERRY_ANTHROPIC_CACHE_TTL", "short") == "long"


def test_flag_helper_accepts_common_truthy_spellings(monkeypatch: pytest.MonkeyPatch):
    for value in ("1", "true", "YES", " on "):
        monkeypatch.setenv("SHERRY_ANTHROPIC_CACHE", value)
        assert anthropic_cache._flag("SHERRY_ANTHROPIC_CACHE", False) is True
    monkeypatch.setenv("SHERRY_ANTHROPIC_CACHE", "0")
    assert anthropic_cache._flag("SHERRY_ANTHROPIC_CACHE", True) is False
