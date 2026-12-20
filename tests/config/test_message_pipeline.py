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
