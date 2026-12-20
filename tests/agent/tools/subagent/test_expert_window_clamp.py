"""Expert window overrides never exceed the main agent's caps.

An expert may ask for a larger context/output window than the main agent; the
spawn clamps it (with a warning) instead of failing, so the child always runs
inside the parent's budget.
"""

from __future__ import annotations

import pytest

from agent.tools.subagent.spawn.core import _clamp_expert_windows

pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _main_caps(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MAIN_LLM_MAX_TOKEN", "200000")
    monkeypatch.setenv("MAIN_LLM_MAX_OUTPUT_TOKEN", "8192")


def test_overrides_above_the_main_agent_are_clamped() -> None:
    assert _clamp_expert_windows("researcher", 16_000, 300_000) == (8_192, 200_000)


def test_overrides_within_the_main_agent_pass_through() -> None:
    assert _clamp_expert_windows("researcher", 4_096, 100_000) == (4_096, 100_000)


def test_unset_overrides_stay_unset() -> None:
    assert _clamp_expert_windows("researcher", None, None) == (None, None)


def test_a_request_without_an_expert_is_not_clamped() -> None:
    assert _clamp_expert_windows(None, 16_000, 300_000) == (16_000, 300_000)


def test_an_unset_main_cap_leaves_that_dimension_untouched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MAIN_LLM_MAX_TOKEN", raising=False)
    monkeypatch.delenv("MAIN_LLM_MAX_OUTPUT_TOKEN", raising=False)
    assert _clamp_expert_windows("researcher", 16_000, 300_000) == (16_000, 300_000)
