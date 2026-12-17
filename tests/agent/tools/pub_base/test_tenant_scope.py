"""Tool-facing tenant path containment."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent.tools.pub_base.tenant_scope import TenantError, scoped_path, validate_tenant

pytestmark = [pytest.mark.unit]


def test_default_tenant_keeps_legacy_path(tmp_path: Path):
    assert scoped_path(tmp_path, None, "raw", "a.md") == (tmp_path / "raw" / "a.md").resolve()


def test_tenant_gets_a_dedicated_child_root(tmp_path: Path):
    assert (
        scoped_path(tmp_path, "acme", "raw", "a.md")
        == (tmp_path / "acme" / "raw" / "a.md").resolve()
    )


def test_tenant_path_rejects_traversal(tmp_path: Path):
    with pytest.raises(TenantError):
        scoped_path(tmp_path, "acme", "..", "other", "a.md")
    with pytest.raises(TenantError):
        scoped_path(tmp_path, "acme", "/etc/passwd")


def test_invalid_tenant_is_rejected_before_path_build(tmp_path: Path):
    with pytest.raises(TenantError):
        validate_tenant("../acme")
    with pytest.raises(TenantError):
        scoped_path(tmp_path, "../acme", "raw")
