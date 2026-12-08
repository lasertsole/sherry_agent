"""Business invariants of the gateway bind address and loopback auth policy."""

import pytest

from config.features.infra_side.gateway import (
    DEFAULT_ALLOWED_ORIGINS,
    DEV_ALLOWED_ORIGINS,
    GATEWAY,
    _build_gateway,
)

pytestmark = [pytest.mark.unit]


def test_bind_address_is_loopback_and_port_is_valid() -> None:
    # A packaged desktop gateway must never listen on all interfaces by default.
    built = _build_gateway({})
    assert built["api_host"] in {"127.0.0.1", "localhost", "::1"}
    assert 0 < built["api_port"] < 65536


def test_default_origins_exclude_dev_servers() -> None:
    # Audit M4: a local page on :3000 must not be able to read /auth/token.
    allowed = set(GATEWAY["allowed_origins"])
    assert allowed == set(DEFAULT_ALLOWED_ORIGINS)
    assert not allowed & set(DEV_ALLOWED_ORIGINS)


def test_security_guards_keep_their_safe_defaults() -> None:
    built = _build_gateway({})
    assert built["csrf_guard_enabled"] is True
    assert built["require_token"] is False  # loopback bootstrapping stays painless
    assert built["csp"] == ""  # empty means the shipped policy


def test_security_flags_are_bools_and_parse_both_spellings() -> None:
    built = _build_gateway({})
    assert isinstance(built["require_token"], bool)
    assert isinstance(built["csrf_guard_enabled"], bool)
    # CSRF can be turned off only by an explicit opt-out.
    explicit = _build_gateway({"SHERRY_GATEWAY_REQUIRE_TOKEN": "yes", "SHERRY_CSRF_GUARD": "off"})
    assert explicit["require_token"] is True
    assert explicit["csrf_guard_enabled"] is False
