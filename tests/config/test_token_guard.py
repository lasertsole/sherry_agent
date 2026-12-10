"""Unit contract for ``config/features/agent_side/token_guard.py``.

The 200K floor is the single source of truth shared by the server boot gate,
``built_agent()``, the subagent spawn path and the .env write path.
"""

import pytest

from config.features import (
    MIN_REQUIRED_MAX_TOKEN,
    TokenGuardError,
    assert_agent_windows_valid,
    assert_max_output_valid,
    assert_max_token_valid,
)
from config.features.agent_side import MAX_TOKENS_BOOST
from config.features.agent_side import token_guard
from config.features.agent_side.token_guard import MIN_MAX_OUTPUT_TOKEN

pytestmark = [pytest.mark.unit]


def test_threshold_is_200k():
    assert token_guard.MIN_REQUIRED_MAX_TOKEN == 200_000
    assert MIN_REQUIRED_MAX_TOKEN == 200_000


class TestAssertMaxTokenValid:
    def test_none_value_raises(self):
        with pytest.raises(TokenGuardError, match="not set"):
            assert_max_token_valid("MAIN_LLM_MAX_TOKEN", None)

    def test_value_below_minimum_raises(self):
        with pytest.raises(TokenGuardError, match="below the minimum"):
            assert_max_token_valid("MAIN_LLM_MAX_TOKEN", MIN_REQUIRED_MAX_TOKEN - 1)

    def test_error_names_the_offending_key(self):
        with pytest.raises(TokenGuardError, match="AUXILIARY_LLM_MAX_TOKEN"):
            assert_max_token_valid("AUXILIARY_LLM_MAX_TOKEN", 65_536)

    def test_value_at_minimum_passes(self):
        assert_max_token_valid("MAIN_LLM_MAX_TOKEN", MIN_REQUIRED_MAX_TOKEN)

    def test_value_above_minimum_passes(self):
        assert_max_token_valid("AUXILIARY_LLM_MAX_TOKEN", MIN_REQUIRED_MAX_TOKEN * 2)


class TestAssertMaxOutputValid:
    def test_unset_is_valid(self):
        assert_max_output_valid("MAIN_LLM_MAX_OUTPUT_TOKEN", None)

    def test_below_8k_raises(self):
        with pytest.raises(TokenGuardError, match="8K"):
            assert_max_output_valid("MAIN_LLM_MAX_OUTPUT_TOKEN", MIN_MAX_OUTPUT_TOKEN - 1)

    def test_at_8k_passes(self):
        assert_max_output_valid("MAIN_LLM_MAX_OUTPUT_TOKEN", MIN_MAX_OUTPUT_TOKEN)

    def test_error_names_the_key(self):
        with pytest.raises(TokenGuardError, match="AUXILIARY_LLM_MAX_OUTPUT_TOKEN"):
            assert_max_output_valid("AUXILIARY_LLM_MAX_OUTPUT_TOKEN", 4096)


class TestFloorRelationships:
    """The two floors are independent: context window vs. per-request output."""

    def test_context_floor_is_strictly_larger_than_output_floor(self):
        assert MIN_REQUIRED_MAX_TOKEN > MIN_MAX_OUTPUT_TOKEN > 0

    def test_output_floor_matches_the_shipped_default_cap(self):
        """The default output cap equals the floor, so a default config never trips it."""
        assert MIN_MAX_OUTPUT_TOKEN == MAX_TOKENS_BOOST["default_max_tokens"]

    def test_guard_error_is_a_runtime_error(self):
        assert issubclass(TokenGuardError, RuntimeError)

    def test_error_message_states_the_numeric_context_floor(self):
        with pytest.raises(TokenGuardError, match=str(MIN_REQUIRED_MAX_TOKEN)):
            assert_max_token_valid("MAIN_LLM_MAX_TOKEN", MIN_REQUIRED_MAX_TOKEN - 1)

    def test_output_value_above_the_floor_is_accepted(self):
        assert_max_output_valid("MAIN_LLM_MAX_OUTPUT_TOKEN", MIN_MAX_OUTPUT_TOKEN * 2)


class TestAgentWindowsGate:
    """Every role family meets the floors, and no role exceeds the main agent."""

    def _valid_base(self) -> dict[str, str]:
        return {
            "MAIN_LLM_MAX_TOKEN": "200000",
            "AUXILIARY_LLM_MAX_TOKEN": "200000",
        }

    def test_all_defaults_pass(self):
        assert_agent_windows_valid(self._valid_base())

    def test_an_unset_auxiliary_falls_back_to_the_below_floor_default(self):
        with pytest.raises(TokenGuardError, match="AUXILIARY_LLM_MAX_TOKEN"):
            assert_agent_windows_valid({"MAIN_LLM_MAX_TOKEN": "200000"})

    @pytest.mark.parametrize(
        "prefix",
        ["EXECUTOR_LLM", "RESEARCHER_LLM", "REVIEWER_LLM", "LIBRARIAN_LLM"],
    )
    def test_every_subagent_role_gets_the_200k_floor(self, prefix):
        env = {**self._valid_base(), f"{prefix}_MAX_TOKEN": "100000"}
        with pytest.raises(TokenGuardError, match=f"{prefix}_MAX_TOKEN"):
            assert_agent_windows_valid(env)

    def test_a_role_context_larger_than_main_is_refused(self):
        env = {**self._valid_base(), "RESEARCHER_LLM_MAX_TOKEN": "300000"}
        with pytest.raises(TokenGuardError, match="must not exceed"):
            assert_agent_windows_valid(env)

    def test_a_role_output_larger_than_main_is_refused(self):
        env = {
            **self._valid_base(),
            "MAIN_LLM_MAX_OUTPUT_TOKEN": "8192",
            "REVIEWER_LLM_MAX_OUTPUT_TOKEN": "16384",
        }
        with pytest.raises(TokenGuardError, match="must not exceed"):
            assert_agent_windows_valid(env)

    def test_an_unset_main_output_leaves_role_outputs_uncompared(self):
        # No explicit main cap: the provider default applies, nothing to compare.
        env = {**self._valid_base(), "REVIEWER_LLM_MAX_OUTPUT_TOKEN": "16384"}
        assert_agent_windows_valid(env)

    def test_a_non_integer_value_is_refused(self):
        with pytest.raises(TokenGuardError, match="must be an integer"):
            assert_agent_windows_valid({"MAIN_LLM_MAX_TOKEN": "abc"})
