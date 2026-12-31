"""Shared accessibility-tree plumbing for the three platform backends."""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import replace
from pathlib import Path

from config.features import DESKTOP_AGENT

from .base import DesktopState, UIElement
from .pixel import PixelBackend


def ensure_pyatspi_path() -> None:
    """Expose Debian/Ubuntu's pure-Python ``pyatspi`` to a uv Python venv.

    The apt package installs into ``/usr/lib/python3/dist-packages`` while uv's
    standalone Python only searches its venv. Append (never prepend) the path so
    a Python-3.13 PyGObject in the venv wins over the system 3.12 ``gi``.
    """
    try:
        if importlib.util.find_spec("pyatspi") is not None:
            return
    except (ImportError, ValueError):
        pass
    for candidate in ("/usr/lib/python3/dist-packages",):
        directory = Path(candidate)
        if directory.is_dir() and candidate not in sys.path:
            sys.path.append(candidate)


def _clip(text: object) -> str:
    limit = int(DESKTOP_AGENT["state_max_text_chars"])
    value = "" if text is None else str(text)
    return value if len(value) <= limit else value[: max(0, limit - 1)] + "…"


class SemanticBackend(PixelBackend):
    """Pixel layer + the common bounds applied to every platform's L2 tree."""

    @property
    def semantic(self) -> bool:
        return True

    def finalize_state(
        self,
        app: str,
        elements: list[UIElement],
        window: str = "",
        pid: int | None = None,
    ) -> DesktopState:
        cap = int(DESKTOP_AGENT["state_max_elements"])
        clipped = [
            replace(
                element,
                index=index + 1,
                name=_clip(element.name),
                value=_clip(element.value),
            )
            for index, element in enumerate(elements[:cap])
        ]
        return DesktopState(app=app, window=window, elements=tuple(clipped), pid=pid)
