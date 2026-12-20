"""Path seams read through the PACKAGE module at call time.

``TEMP_DIR`` and ``current_project_dir`` are attributes of
``server.service.browser_manager`` (the package re-exports them). Tests patch
those attributes with ``monkeypatch.setattr(bm, ...)``; resolving them through
the package keeps that contract working now that the implementation lives in
sibling modules.
"""

from __future__ import annotations

from pathlib import Path


def temp_dir() -> Path:
    """The scratch root, read from the package attribute (patchable)."""
    from server.service import browser_manager as facade

    return facade.TEMP_DIR


def project_dir(session_id: str | None) -> Path:
    """The session's project directory, read from the package attribute (patchable)."""
    from server.service import browser_manager as facade

    return facade.current_project_dir(session_id)
