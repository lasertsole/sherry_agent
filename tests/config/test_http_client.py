"""Business invariants of the outbound HTTP client trust settings."""

import pytest

from config.features.infra_side.http_client import HTTP_CLIENT, _build_http_client

pytestmark = [pytest.mark.unit]


def test_tls_verification_is_on_by_default() -> None:
    # 1 = verify TLS certificates. A shipped default of 0 would silently
    # downgrade every cloud model client to unverified connections.
    assert HTTP_CLIENT["verify_tls"] in (0, 1)
    assert HTTP_CLIENT["verify_tls"] == 1


def test_env_var_name_is_a_prefixed_identifier() -> None:
    # The value must be a real, externally settable variable name, not a label.
    name = HTTP_CLIENT["verify_tls_env_var"]
    assert name and name.strip() == name
    assert name.startswith("SHERRY_")


def test_env_var_field_points_at_the_flag_the_builder_reads() -> None:
    # Guard against drift between the advertised variable and the real read.
    name = HTTP_CLIENT["verify_tls_env_var"]
    assert _build_http_client({name: "0"})["verify_tls"] == 0
    assert _build_http_client({name: "1"})["verify_tls"] == 1


def test_missing_env_keeps_the_secure_default() -> None:
    assert _build_http_client({})["verify_tls"] == 1
