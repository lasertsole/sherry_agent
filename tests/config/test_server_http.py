"""Business invariants of the HTTP server tunables."""

import pytest

from config.features.infra_side.server_http import SERVER_HTTP

pytestmark = [pytest.mark.unit]

MEDIA_MAPS = (
    ("audio", SERVER_HTTP["audio_content_type_to_ext"], SERVER_HTTP["audio_default_ext"]),
    ("image", SERVER_HTTP["image_content_type_to_ext"], SERVER_HTTP["image_default_ext"]),
    ("video", SERVER_HTTP["video_content_type_to_ext"], SERVER_HTTP["video_default_ext"]),
)


def test_pagination_and_content_caps_are_ordered_and_positive() -> None:
    assert SERVER_HTTP["turn_page_size"] > 0
    # The shipped AGENTS.md template is ~4.6K chars; the prompt cap must be
    # able to hold it and must exceed the tighter memory-entry cap.
    assert (
        0
        < SERVER_HTTP["memory_max_content_length"]
        < SERVER_HTTP["system_prompt_max_content_length"]
    )


def test_media_default_extensions_are_declared() -> None:
    # A default that no MIME type maps to is unreachable configuration.
    for media, mapping, default in MEDIA_MAPS:
        assert default in mapping.values(), f"{media} default {default!r} is not in its MIME map"


def test_all_declared_extensions_start_with_a_dot() -> None:
    for media, mapping, default in MEDIA_MAPS:
        assert all(extension.startswith(".") for extension in mapping.values()), media
        assert default.startswith(".")
    assert all(
        extension.startswith(".") for extension in SERVER_HTTP["knowledge_graph_allowed_ext"]
    )


def test_model_group_prefixes_are_a_subset_of_all_group_prefixes() -> None:
    # Model-profile cards are a rendering mode of env groups, never a separate
    # namespace: every prefix must still appear in the full display order.
    groups = SERVER_HTTP["env_group_prefixes"]
    model_groups = SERVER_HTTP["env_model_group_prefixes"]
    assert model_groups
    assert set(model_groups) <= set(groups)
    assert len(groups) == len(set(groups))
    assert len(model_groups) == len(set(model_groups))
    assert not set(SERVER_HTTP["env_panel_hidden_prefixes"]) & set(model_groups)
