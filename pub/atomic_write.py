"""Leaf atomic text writes — importable DURING ``config`` initialisation.

``pub.func`` is a heavy package: its ``__init__`` imports the validator, the
message pipeline and other modules that reach back into ``config``. A config
module that seeds a file at IMPORT time (``config/models_settings.py``'s
module-level ``ensure_models_config_file()``, reached from ``config.path``)
therefore cannot import ``pub.func.atomic_replace`` without a circular import.
This module has no package-level imports of its own beyond ``pub/__init__``
(empty), so it is safe there.

Same contract as ``pub.func.atomic_replace.atomic_write_text``: a same-directory
temp file, flushed and fsync-ed, then a symlink-preserving ``os.replace``.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path


def _replace(tmp_path: str, target: Path) -> str:
    """Move *tmp_path* onto *target*, preserving a symlinked target."""
    target_str = str(target)
    real_path = os.path.realpath(target_str) if os.path.islink(target_str) else target_str
    os.replace(tmp_path, real_path)
    return real_path


def atomic_write_text(target: str | Path, text: str, *, encoding: str = "utf-8") -> str:
    """Write *text* to *target* crash-safely; returns the replaced real path."""
    target_path = Path(target)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target_path.name}.", suffix=".tmp", dir=str(target_path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding=encoding) as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        return _replace(tmp_name, target_path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
