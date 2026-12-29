"""Desktop automation (CUA): opt-in native-app sensing and control.

The feature is OFF by default: while ``enabled`` is 0 the ``desktop`` tool is
not registered, its skill is absent from the index and no desktop library is
imported. Turning it on registers ONE merged tool whose verbs cover both the
pixel layer (screenshot / coordinate input / keyboard) and, when the platform
library is installed, the semantic accessibility tree.

All numeric bounds live here (never inline in a tool): the backend clamps
element counts and text lengths, and the tool clamps screenshot payloads.
``backend_hint`` exists for tests and kiosk deployments: leave it empty for
platform auto-detection, or pin ``win32`` / ``darwin`` / ``linux`` / ``pixel``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import TypedDict

from config.features._env import _env_int


class DesktopAgentConfig(TypedDict):
    """Bounds and switches for native desktop automation."""

    #: 1 = register the desktop tool. Default 0 (off).
    enabled: int
    enabled_env_var: str
    #: 1 = a state-changing verb's answer also carries a fresh screenshot.
    auto_screenshot: int
    auto_screenshot_env_var: str
    #: 1 = pixel-level control when no accessibility backend is available.
    allow_pixel_fallback: int
    allow_pixel_fallback_env_var: str
    #: 1 = the first desktop call in a session suspends for an approval card.
    require_approval: int
    require_approval_env_var: str
    #: Force a backend instead of platform detection; "" = auto.
    backend_hint: str
    backend_hint_env_var: str
    #: Screenshot scale (1.0 = native pixels, 0.5 = half-size).
    screenshot_scale: float
    #: Largest screenshot carried to the model (bytes).
    screenshot_max_bytes: int
    #: Accessibility elements returned by ``get_state`` before truncation.
    state_max_elements: int
    #: Characters per accessibility element name/value.
    state_max_text_chars: int
    #: Budget for one backend operation (seconds).
    op_timeout_s: float
    #: Pause after a click so the UI can settle (seconds).
    click_delay_s: float


def _build_desktop_agent(env: Mapping[str, str] | None = None) -> DesktopAgentConfig:
    source = env if env is not None else os.environ
    return {
        "enabled": _env_int("SHERRY_DESKTOP_AGENT_ENABLED", 0, source),
        "enabled_env_var": "SHERRY_DESKTOP_AGENT_ENABLED",
        "auto_screenshot": _env_int("SHERRY_DESKTOP_AUTO_SCREENSHOT", 0, source),
        "auto_screenshot_env_var": "SHERRY_DESKTOP_AUTO_SCREENSHOT",
        "allow_pixel_fallback": _env_int("SHERRY_DESKTOP_ALLOW_PIXEL_FALLBACK", 1, source),
        "allow_pixel_fallback_env_var": "SHERRY_DESKTOP_ALLOW_PIXEL_FALLBACK",
        "require_approval": _env_int("SHERRY_DESKTOP_REQUIRE_APPROVAL", 1, source),
        "require_approval_env_var": "SHERRY_DESKTOP_REQUIRE_APPROVAL",
        "backend_hint": str(source.get("SHERRY_DESKTOP_BACKEND", "") or "").strip().lower(),
        "backend_hint_env_var": "SHERRY_DESKTOP_BACKEND",
        "screenshot_scale": 1.0,
        "screenshot_max_bytes": 8 * 1024 * 1024,
        "state_max_elements": 200,
        "state_max_text_chars": 140,
        "op_timeout_s": 8.0,
        "click_delay_s": 0.3,
    }


DESKTOP_AGENT: DesktopAgentConfig = _build_desktop_agent()
