"""Business invariants of the WebSocket stream retry and flattening tunables."""

import pytest

from config.features.infra_side.ws_stream import WS_STREAM

pytestmark = [pytest.mark.unit]


def test_continuation_retries_are_positive() -> None:
    assert WS_STREAM["max_continuation_retries"] > 0


def test_reasoning_only_retries_are_bounded_by_continuation_retries() -> None:
    # A reasoning-only blank is a narrower failure than a lost continuation;
    # spending more retries on it would stall streams for no benefit.
    assert 0 < WS_STREAM["max_reasoning_only_retries"] <= WS_STREAM["max_continuation_retries"]


def test_drain_error_backoff_is_positive() -> None:
    # Zero or negative backoff spins the drain loop on a persistent error.
    assert WS_STREAM["drain_error_backoff_s"] > 0


def test_flatten_depth_is_deeper_than_one() -> None:
    # Flattening only matters for nested streams; a depth of one is a no-op.
    assert WS_STREAM["max_flatten_depth"] > 1


def test_diag_headers_are_unique_lowercase_http_names() -> None:
    headers = WS_STREAM["stream_diag_headers"]
    assert headers
    assert len(headers) == len(set(headers))
    assert all(header and header == header.lower() for header in headers)
