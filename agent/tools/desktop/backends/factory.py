"""Backend selection: platform auto-detection with explicit pinning and fallback."""

from __future__ import annotations

import importlib.util
import sys

from config.features import DESKTOP_AGENT

from .base import DesktopBackend
from .pixel import PixelBackend

#: Platform -> (module to probe, backend class module, class name).
_PLATFORMS: dict[str, tuple[str, str, str]] = {
    "win32": ("pywinauto", "windows", "WindowsBackend"),
    "darwin": ("atomacos", "macos", "MacBackend"),
    "linux": ("pyatspi", "linux", "LinuxBackend"),
}


def _available(module: str) -> bool:
    try:
        if module == "pyatspi":
            from ._semantic import ensure_pyatspi_path

            ensure_pyatspi_path()
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def _load(kind: str) -> DesktopBackend:
    if kind == "pixel":
        return PixelBackend()
    platform = sys.platform
    if kind == "auto":
        kind = "win32" if platform == "win32" else "darwin" if platform == "darwin" else "linux"
    module_name, backend_module, class_name = _PLATFORMS[kind]
    if not _available(module_name):
        raise RuntimeError(
            f"{module_name} is not installed; the {kind} accessibility backend is unavailable"
        )
    module = __import__(f"agent.tools.desktop.backends.{backend_module}", fromlist=[class_name])
    backend: DesktopBackend = getattr(module, class_name)()
    return backend


def create_backend() -> DesktopBackend:
    """Build the configured backend, falling back to pixels when permitted."""
    hint = str(DESKTOP_AGENT.get("backend_hint", "") or "").strip().lower() or "auto"
    if hint == "auto":
        platform = sys.platform
        kind = "win32" if platform == "win32" else "darwin" if platform == "darwin" else "linux"
        if _available(_PLATFORMS[kind][0]):
            return _load(kind)
        if not DESKTOP_AGENT["allow_pixel_fallback"]:
            raise RuntimeError(
                f"no accessibility backend on {platform} and pixel fallback is disabled"
            )
        return PixelBackend()
    return _load(hint)
