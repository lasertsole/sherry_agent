"""Tool-facing tenant validation and containment helpers.

Knowledge-base skills can use :mod:`runtime.session.tenant` directly; this
module gives tool code the same contract plus the existing path containment
gate, so a tenant-scoped path can never be used to escape its root.
"""

from __future__ import annotations

from pathlib import Path

from runtime.session.tenant import DEFAULT_TENANT, TenantError, validate_tenant

from .path_utils import PathOutOfBoundsError, resolve_within

__all__ = ["DEFAULT_TENANT", "TenantError", "scoped_path", "validate_tenant"]


def scoped_path(base: Path, tenant: str | None, *parts: str) -> Path:
    """Resolve ``parts`` below ``base/<tenant>`` and reject any escape.

    ``default`` resolves to the legacy ``base`` root; other tenants get their
    own child directory. Relative parts only: absolute paths and ``..`` are
    rejected before filesystem access.
    """
    value = validate_tenant(tenant)
    root = Path(base).expanduser().resolve()
    scoped = root if value == DEFAULT_TENANT else (root / value).resolve()
    if scoped != root and not scoped.is_relative_to(root):
        raise TenantError("tenant scope escaped its base directory")
    for part in parts:
        if not part or Path(part).is_absolute() or ".." in Path(part).parts:
            raise TenantError("tenant-scoped path parts must be relative and contained")
    try:
        return resolve_within(scoped, str(Path(*parts))) if parts else scoped
    except PathOutOfBoundsError as exc:
        raise TenantError("tenant-scoped path escaped its root") from exc
