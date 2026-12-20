"""Business invariants of the untrusted-tool-output wrapping defaults.

The advisory is prompt-visible and paid for on every turn that reads a wrapped
result, so it must be short, explicit that the content is data, and clear that
only the user outside the block may issue instructions.
"""

import pytest

from config.features.agent_side.untrusted_output import UNTRUSTED_OUTPUT

pytestmark = [pytest.mark.unit]

_MAX_ADVISORY_CHARS = 1000


def test_wrapping_is_enabled_by_default():
    """Untrusted results must be fenced before the model reads them."""
    assert UNTRUSTED_OUTPUT["enabled"] is True


def test_advisory_is_nonempty_and_bounded():
    """A short preamble is acceptable; an unbounded one would burn every turn."""
    advisory = UNTRUSTED_OUTPUT["advisory"]
    assert advisory.strip()
    assert len(advisory) <= _MAX_ADVISORY_CHARS


def test_advisory_states_that_content_is_data_not_instructions():
    """The core anti-injection message must survive any wording edit."""
    advisory = UNTRUSTED_OUTPUT["advisory"].lower()
    assert "data" in advisory
    assert "instructions" in advisory


def test_advisory_reserves_instruction_authority_to_the_user():
    """The model must know that directives inside the block are not authoritative."""
    advisory = UNTRUSTED_OUTPUT["advisory"].lower()
    assert "user" in advisory
    assert "outside this block" in advisory
