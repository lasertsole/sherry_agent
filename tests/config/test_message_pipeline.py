"""Business invariants of the message-pipeline caps."""

import pytest

from config.features import TOOLS_TIMEOUTS
from config.features.infra_side.message_pipeline import MESSAGE_PIPELINE

pytestmark = [pytest.mark.unit]


def test_slice_cap_is_positive_and_bounded() -> None:
    # The cap must admit a useful last turn without letting one turn consume
    # the whole context window.
    assert 0 < MESSAGE_PIPELINE["slice_last_turn_token_max"] <= 100_000


def test_slice_cap_holds_more_than_one_message() -> None:
    # A cap at or below a single message's budget would make slicing useless.
    assert (
        MESSAGE_PIPELINE["slice_last_turn_token_max"]
        > TOOLS_TIMEOUTS["session_messages_per_message_token_budget"]
    )


def test_protected_tools_cannot_be_mutated_at_runtime() -> None:
    # A mutable default would let one call site silently change dedup policy
    # for every other caller in the process.
    protected = MESSAGE_PIPELINE["tool_output_dedup_default_protected_tools"]
    assert isinstance(protected, frozenset)
    assert getattr(protected, "add", None) is None
    assert getattr(protected, "remove", None) is None


def test_dedup_protection_is_opt_in() -> None:
    # No tool is protected initially, so the shipped behavior is uniform
    # dedup until a deployment opts a tool out.
    assert not MESSAGE_PIPELINE["tool_output_dedup_default_protected_tools"]
