"""Guards for the lazy Robyn TestClient helper (T1: no silent module-wide skips)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit]

_REPO_ROOT = Path(__file__).resolve().parents[2]

# Runs in a clean subprocess so the injected stub never pollutes the main
# process's ``sys.modules`` (where a real robyn is installed).
_NO_ROBYN_SCRIPT = """
import builtins

_real_import = builtins.__import__


def _blocked(name, *args, **kwargs):
    if (name == "robyn" or name.startswith("robyn.")) and name not in __import__("sys").modules:
        raise ModuleNotFoundError("No module named 'robyn'")
    return _real_import(name, *args, **kwargs)


builtins.__import__ = _blocked

from tests.support import robyn_client

assert robyn_client.install_robyn_stub_if_missing() is True
import sys
assert getattr(sys.modules["robyn"], "_sherry_test_stub", False) is True

from server.trigger.csrf import csrf_verdict
from server.trigger.security_headers import security_headers

assert csrf_verdict("GET", "https://evil.example", None, "cross-site") is None
assert security_headers()["X-Content-Type-Options"] == "nosniff"

client = robyn_client.robyn_test_client(object())
try:
    client.get("/anything")
except pytest.skip.Exception:
    pass
else:
    raise AssertionError("lazy client must skip per-test, not fail collection")
"""


def test_policy_tests_still_run_when_robyn_is_absent() -> None:
    """A missing robyn wheel must not hide policy-only security tests (T1)."""
    result = subprocess.run(
        [sys.executable, "-c", "import pytest\n" + _NO_ROBYN_SCRIPT],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_no_security_gate_test_uses_module_level_skip() -> None:
    """Module-level skip hides policy tests alongside pipeline tests."""
    files = [
        "tests/server/trigger/test_gateway_auth_pipeline.py",
        "tests/server/trigger/test_security_headers.py",
        "tests/server/trigger/test_csrf_guard.py",
        "tests/server/trigger/test_lsp_config_routes.py",
        "tests/server/trigger/test_memory_entries_routes.py",
        "tests/superagent/test_spike_http_loopback.py",
        "tests/superagent/test_sherry_integration.py",
        "tests/superagent/test_production_hooks_http.py",
    ]
    for rel in files:
        text = (_REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "allow_module_level=True" not in text, rel
        assert 'pytest.importorskip("robyn.testing"' not in text, rel
        assert "robyn_test_client(app)" in text, rel
