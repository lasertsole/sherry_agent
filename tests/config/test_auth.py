"""Business invariants of the login, JWT, cookie and lockout configuration."""

import pytest

from config.features.infra_side.auth import build_auth

pytestmark = [pytest.mark.unit]


def test_defaults_keep_a_fresh_install_open() -> None:
    # Progressive rollout: enforcement is a deliberate opt-in, while the
    # non-loopback gate is on so remote access is protected once enabled.
    built = build_auth({})
    assert built["enabled"] is False
    assert built["require_auth_non_loopback"] is True


def test_token_lifetimes_are_ordered() -> None:
    built = build_auth({})
    assert 0 < built["ws_ticket_ttl_seconds"] < built["session_ttl_seconds"]
    assert 0 < built["session_ttl_seconds"] < built["refresh_ttl_seconds"]


def test_jwt_secret_is_ephemeral_by_default() -> None:
    built = build_auth({})
    # Empty secret means a per-boot random key: old JWTs die with the process.
    assert built["jwt_secret"] == ""
    assert built["jwt_algorithm"] == "HS256"
    assert built["jwt_issuer"]


def test_scrypt_parameters_meet_the_owasp_floor() -> None:
    built = build_auth({})
    assert built["scrypt_n"] >= 2**14
    assert built["scrypt_n"] & (built["scrypt_n"] - 1) == 0  # power of two
    assert built["scrypt_r"] >= 8
    assert built["scrypt_p"] >= 1
    assert built["scrypt_dklen"] >= 32


def test_cookies_are_distinct_and_refresh_is_scoped() -> None:
    built = build_auth({})
    assert built["cookie_name"] != built["refresh_cookie_name"]
    assert built["cookie_path"] == "/"
    assert built["refresh_cookie_path"].startswith("/auth/")
    assert built["refresh_cookie_path"] != built["cookie_path"]
    assert built["cookie_samesite"] == "strict"
    assert built["ws_ticket_cache_size"] > 0


def test_lockout_escalation_bounds_are_sane() -> None:
    built = build_auth({})
    assert 0 < built["min_password_length"]
    assert 0 < built["login_max_attempts"]
    assert 0 < built["login_lockout_base_seconds"] <= built["login_lockout_max_seconds"]
    assert 0 < built["login_attempt_window_seconds"]
