"""Business invariants of the inbound WebSocket rate-limit config."""

import pytest

from config.features.infra_side.ws_rate_limit import WS_RATE_LIMIT

pytestmark = [pytest.mark.unit]


def test_master_switch_defaults_to_enabled() -> None:
    # Disabling restores the fail-open unlimited behavior; the shipped policy
    # is a process-local limiter, so the default must be the enabled side.
    assert isinstance(WS_RATE_LIMIT["enabled"], bool)
    assert WS_RATE_LIMIT["enabled"] is True


def test_sustained_frame_rate_is_positive() -> None:
    # rate_limit.py feeds this into the token refill rate; a non-positive rate
    # would refuse every inbound frame instead of merely throttling bursts.
    assert WS_RATE_LIMIT["frames_per_second"] > 0


def test_burst_capacity_exceeds_one_second_of_refill() -> None:
    # ``burst`` is the bucket capacity a client may spend at once. It has to
    # cover more than a single second of sustained refill to admit a genuine
    # initial burst without rejecting the first frames of a session.
    assert WS_RATE_LIMIT["burst"] > WS_RATE_LIMIT["frames_per_second"]


def test_ticket_bucket_is_positive() -> None:
    # /auth/ws-ticket issuance cap; a zero cap would break WS handshakes
    # outright rather than just slowing down reconnects.
    assert WS_RATE_LIMIT["ws_tickets_per_minute"] > 0
