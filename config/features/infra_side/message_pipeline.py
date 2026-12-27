"""Message-pipeline caps for last-turn slicing."""

from typing import TypedDict


class MessagePipelineConfig(TypedDict):
    """Message-pipeline caps for last-turn slicing."""

    slice_last_turn_token_max: int


MESSAGE_PIPELINE: MessagePipelineConfig = {
    "slice_last_turn_token_max": 6000,
}
