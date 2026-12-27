"""Business invariants of the shared token-estimation constants.

Field presence and types are covered by ``test_features_contracts``; this
module locks the density ordering (CJK vs prose vs JSON) and the multimodal
block floors that keep a base64 payload from being counted as text.
"""

import pytest

from config.features.agent_side.token_estimation import TOKEN_ESTIMATION

pytestmark = [pytest.mark.unit]


def test_cjk_text_is_denser_than_ascii() -> None:
    """A CJK character costs roughly twice an ASCII character's tokens."""
    assert 0 < TOKEN_ESTIMATION["chars_per_token_cjk"] < TOKEN_ESTIMATION["chars_per_token"]


def test_json_wire_payloads_are_sparser_than_prose() -> None:
    """Repeated structural keys collapse into fewer tokens per character."""
    assert TOKEN_ESTIMATION["chars_per_token"] < TOKEN_ESTIMATION["chars_per_token_json"]


def test_multimodal_block_costs_are_positive_and_ordered() -> None:
    """Unknown blocks are charged at least the image floor; video costs most."""
    assert (
        TOKEN_ESTIMATION["tokens_per_unknown_block"] >= TOKEN_ESTIMATION["tokens_per_image_block"]
    )
    assert TOKEN_ESTIMATION["tokens_per_audio_block"] < TOKEN_ESTIMATION["tokens_per_video_block"]
    assert TOKEN_ESTIMATION["tokens_per_image_block"] > 0
    assert TOKEN_ESTIMATION["tokens_per_audio_block"] > 0


def test_all_estimation_constants_are_positive() -> None:
    """A zero or negative divisor would break every truncation helper."""
    values = (
        TOKEN_ESTIMATION["chars_per_token"],
        TOKEN_ESTIMATION["chars_per_token_cjk"],
        TOKEN_ESTIMATION["chars_per_token_json"],
        TOKEN_ESTIMATION["tokens_per_image_block"],
        TOKEN_ESTIMATION["tokens_per_audio_block"],
        TOKEN_ESTIMATION["tokens_per_video_block"],
        TOKEN_ESTIMATION["tokens_per_unknown_block"],
    )
    assert all(value > 0 for value in values)
