"""Business invariants of the live-stream safety filter defaults.

An untouched install must keep the pre-filter behaviour: the filter is off, no
LLM moderation model is configured, and the operator-owned rules file is a plain
relative JSON path rather than a bundled word list.
"""

import pytest

from config.features.agent_side.safety_filter import SAFETY_FILTER

pytestmark = [pytest.mark.unit]

_MODERATION_MODES = frozenset({"off", "on_keyword_hit", "always"})


def test_moderation_mode_is_one_of_the_documented_values():
    """An unknown mode would silently change which hook performs the review."""
    assert SAFETY_FILTER["llm_moderation_mode"] in _MODERATION_MODES


def test_shipped_install_does_not_enable_llm_moderation():
    """With no model configured, moderation stays off regardless of mode."""
    assert SAFETY_FILTER["llm_moderation_mode"] == "off"
    assert SAFETY_FILTER["llm_moderation_model"] == ""


def test_buffer_and_log_bounds_are_positive():
    """Hold-back and log capacity must both be usable; zero would disable them."""
    assert SAFETY_FILTER["stream_buffer_window"] > 0
    assert SAFETY_FILTER["log_max_entries"] > 0


def test_refusal_and_replacement_messages_are_nonempty():
    """Empty substitutes would let blocked content through unchanged."""
    assert SAFETY_FILTER["safe_refusal_message"].strip()
    assert SAFETY_FILTER["safe_replacement_message"].strip()


def test_keyword_file_is_a_relative_json_rules_file():
    """The rules file is operator-owned and resolved against the workspace."""
    keyword_file = SAFETY_FILTER["keyword_file"]
    assert keyword_file.strip()
    assert keyword_file.endswith(".json")
    assert not keyword_file.startswith("/")
