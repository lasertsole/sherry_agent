"""The browser manager package (split 2026-12-07; stable facade unchanged).

Every consumer keeps importing from ``server.service.browser_manager`` — the
package re-exports the public surface AND the internal names the tests reach
for (``bm.BrowserPage``, ``bm.TEMP_DIR``, ``bm.current_project_dir``, the JS
templates, the mixins), so the split changed no import path.
"""

from __future__ import annotations

from config.path import SESSIONS_DIR as SESSIONS_DIR
from config.path import TEMP_DIR as TEMP_DIR
from runtime.session.project_dir import current_project_dir as current_project_dir
from ._base import BrowserPage as BrowserPage
from ._base import BrowserTransport as BrowserTransport
from ._base import _BrowserManagerBase as _BrowserManagerBase
from ._debug_capture import _BrowserDebugCaptureMixin as _BrowserDebugCaptureMixin
from ._interaction import _BrowserInteractionMixin as _BrowserInteractionMixin
from ._js_templates import _DEEP_RESOLVE_JS as _DEEP_RESOLVE_JS
from ._js_templates import _ELEMENT_CHECK_JS as _ELEMENT_CHECK_JS
from ._js_templates import _ELEMENT_CLICK_JS as _ELEMENT_CLICK_JS
from ._js_templates import _ELEMENT_DRAG_JS as _ELEMENT_DRAG_JS
from ._js_templates import _ELEMENT_INFO_JS as _ELEMENT_INFO_JS
from ._js_templates import _ELEMENT_POINT_JS as _ELEMENT_POINT_JS
from ._js_templates import _ELEMENT_SELECT_JS as _ELEMENT_SELECT_JS
from ._js_templates import _ELEMENT_STATE_JS as _ELEMENT_STATE_JS
from ._js_templates import _EVALUATE_MAX_CHARS as _EVALUATE_MAX_CHARS
from ._js_templates import _INPUT_KEYS as _INPUT_KEYS
from ._js_templates import _KEY_TABLE as _KEY_TABLE
from ._js_templates import _SNAPSHOT_JS as _SNAPSHOT_JS
from ._js_templates import _TOP_VIEWPORT_POINT_JS as _TOP_VIEWPORT_POINT_JS
from ._js_templates import _WAIT_SELECTOR_JS as _WAIT_SELECTOR_JS
from ._js_templates import _WAIT_TEXT_JS as _WAIT_TEXT_JS
from ._js_templates import _WAIT_VISIBLE_JS as _WAIT_VISIBLE_JS
from ._js_templates import _png_size as _png_size
from ._js_templates import _render_js as _render_js
from ._manager import BrowserManager as BrowserManager
from ._pool import _BrowserPagePoolMixin as _BrowserPagePoolMixin
from ._screencast import _BrowserScreencastMixin as _BrowserScreencastMixin
from ._singleton import get_browser_manager as get_browser_manager
from ._singleton import reset_browser_manager as reset_browser_manager
from ._singleton import shutdown_browser_blocking as shutdown_browser_blocking
from .cdp import (
    CdpConnection as CdpConnection,
    CdpError as CdpError,
    LaunchedBrowser as LaunchedBrowser,
    launch_browser as launch_browser,
    resolve_executable as resolve_executable,
)

__all__ = [
    "BrowserManager",
    "BrowserPage",
    "CdpConnection",
    "CdpError",
    "LaunchedBrowser",
    "get_browser_manager",
    "launch_browser",
    "reset_browser_manager",
    "resolve_executable",
    "shutdown_browser_blocking",
]
