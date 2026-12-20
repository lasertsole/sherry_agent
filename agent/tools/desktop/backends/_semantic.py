"""Shared accessibility-tree plumbing for the three platform backends."""

from __future__ import annotations

from dataclasses import replace

from config.features import DESKTOP_AGENT

from .base import DesktopState, UIElement
from .pixel import PixelBackend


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
