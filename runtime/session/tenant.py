"""Explicit tenant identity for session-scoped knowledge bases.

Fleet already gives every tenant a separate cell/process and a distinct
``SHERRY_HOME``. That is a real filesystem boundary, but it is implicit: the
knowledge-base skills only see process-global roots and cannot refuse a
cross-tenant path at their own boundary. This module makes the tenant an
explicit, validated value and exposes a small path helper so each KB can opt
into physical isolation without changing single-tenant behavior.

Readers and boot priming are fail-open: identity is advisory and must never
break a turn. Path validation, in contrast, fails closed on invalid tenants.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

__all__ = [
    "DEFAULT_TENANT",
    "TENANT_ENV",
    "TenantError",
    "bind_session_tenant",
    "prime_tenant_ids_into_mem",
    "resolve_tenant",
    "scoped_root",
    "session_tenant",
    "validate_tenant",
]

TENANT_ENV = "SHERRY_TENANT"
DEFAULT_TENANT = "default"

# Same contract as fleet's tenant ids, kept here so runtime has no dependency
# on the fleet package. One refactor source: fleet imports this value below.
_TENANT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


class TenantError(ValueError):
    """Raised when a tenant id is malformed or a scoped path escapes its root."""


def validate_tenant(tenant: str | None) -> str:
    """Normalize *tenant* to a safe id; blank means :data:`DEFAULT_TENANT`."""
    value = (tenant or "").strip() or DEFAULT_TENANT
    if not _TENANT_RE.fullmatch(value):
        raise TenantError("tenant must be 1-64 chars: letters, digits, dot, dash, underscore")
    return value


def resolve_tenant() -> str:
    """Tenant of this process, from ``SHERRY_TENANT`` (fleet) or ``default``."""
    return validate_tenant(os.environ.get(TENANT_ENV, ""))


def _read_tenant(session_id: str) -> str | None:
    from runtime import state_register_db, state_register_mem
    from runtime.session.state_keys import StateKey

    for register in (state_register_mem, state_register_db):
        try:
            raw = register.get_state(session_id, StateKey.TENANT_ID, None)
        except Exception:  # noqa: BLE001 - advisory identity, never blocks a turn
            continue
        if isinstance(raw, str) and raw.strip():
            try:
                return validate_tenant(raw)
            except TenantError:
                continue
    return None


def bind_session_tenant(session_id: str, tenant: str | None = None) -> str:
    """Dual-write the session's tenant binding and return the validated id."""
    value = validate_tenant(tenant if tenant is not None else resolve_tenant())
    from runtime import state_register_db, state_register_mem
    from runtime.session.state_keys import StateKey

    for register in (state_register_mem, state_register_db):
        try:
            register.set_state(session_id, StateKey.TENANT_ID, value)
        except Exception:  # noqa: BLE001 - advisory identity, never blocks a turn
            continue
    return value


def session_tenant(session_id: str) -> str:
    """Tenant bound to *session_id*, lazily binding the process tenant if absent."""
    bound = _read_tenant(session_id)
    if bound is not None:
        return bound
    return bind_session_tenant(session_id, resolve_tenant())


def scoped_root(base: Path, tenant: str | None = None) -> Path:
    """Return the physical root for *tenant* under *base*.

    ``default`` keeps the legacy root so existing single-tenant data stays
    visible; every other tenant gets a dedicated child directory. The returned
    path is always resolved and contained under ``base``.
    """
    value = validate_tenant(tenant)
    root = Path(base).expanduser().resolve()
    scoped = root if value == DEFAULT_TENANT else root / value
    resolved = scoped.resolve()
    if resolved != root and not resolved.is_relative_to(root):
        raise TenantError("tenant scope escaped its base directory")
    return resolved


def prime_tenant_ids_into_mem() -> int:
    """Warm the mem tier from persisted tenant bindings (called once at boot)."""
    from runtime import state_register_db, state_register_mem
    from runtime.session.state_keys import StateKey

    warmed = 0
    try:
        for session_id in state_register_db.get_all_session_ids():
            if state_register_mem.get_state(session_id, StateKey.TENANT_ID, None):
                continue
            raw = state_register_db.get_state(session_id, StateKey.TENANT_ID, None)
            if isinstance(raw, str) and raw.strip():
                state_register_mem.set_state(session_id, StateKey.TENANT_ID, validate_tenant(raw))
                warmed += 1
    except Exception:  # noqa: BLE001 - boot must not depend on the mirror
        return warmed
    return warmed
