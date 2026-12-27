"""Lazy Robyn ``TestClient`` helper for pipeline tests.

``robyn.testing`` is not shipped on every platform (notably some Windows
installs). A module-level ``pytest.skip(allow_module_level=True)`` hides the
ENTIRE test module — including pure policy/verdict unit tests that never touch
the HTTP pipeline. This helper keeps the module importable and defers the skip
to the individual pipeline tests that actually drive the client, so the rest of
the module still runs on every OS.

Because ``server.trigger.__init__`` imports ``core`` (which imports ``robyn``,
whose own ``__init__`` imports ``robyn.testing``), a host without ``robyn``
would otherwise fail collection on ``from server.trigger.core import app``.
:func:`install_robyn_stub_if_missing` injects a minimal, explicitly-marked stub
only when ``robyn`` cannot be imported at all, allowing policy tests to run;
:func:`robyn_test_client` returns a lazy skip proxy against that stub. On hosts
with a real ``robyn`` install nothing is stubbed and real ``TestClient`` runs.
"""

from __future__ import annotations

import sys
import types
from typing import Any

import pytest

_STUB_MARKER = "_sherry_test_stub"


class _LazySkipClient:
    """Stand-in for ``robyn.testing.TestClient`` that skips on first use.

    Accessing any HTTP verb (``get``/``post``/``put``/...) raises a per-test
    ``pytest.skip`` instead of failing collection, so policy-only tests in the
    same module continue to run on hosts without ``robyn.testing``.
    """

    def __getattr__(self, name: str) -> Any:
        def _skip(*_args: Any, **_kwargs: Any) -> Any:
            pytest.skip("robyn.testing is unavailable")

        return _skip


def _make_robyn_stub() -> tuple[types.ModuleType, dict[str, types.ModuleType]]:
    """Build the minimal ``robyn`` surface needed to import ``server.trigger``."""

    def _passthrough_decorator(*_args: Any, **_kwargs: Any) -> Any:
        def _decorate(fn: Any) -> Any:
            # ``server.trigger.core`` reads ``@getattr(ws_handler, "on_connect")``
            # and ``on_close`` on the function decorated by ``app.websocket(...)``.
            fn.on_connect = _passthrough_decorator  # type: ignore[attr-defined]
            fn.on_close = _passthrough_decorator  # type: ignore[attr-defined]
            return fn

        return _decorate

    class _StubRobyn:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def __getattr__(self, name: str) -> Any:
            return _passthrough_decorator

    class _StubPayload:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

    robyn = types.ModuleType("robyn")
    setattr(robyn, _STUB_MARKER, True)
    robyn.Robyn = _StubRobyn  # type: ignore[attr-defined]
    robyn.ALLOW_CORS = lambda *_args, **_kwargs: None  # type: ignore[attr-defined]

    def _module_getattr(name: str) -> Any:
        """Synthesize a stub symbol for any ``from robyn import <name>``."""
        if name.startswith("HTTP_"):
            return 500
        return _StubPayload

    robyn.__getattr__ = _module_getattr  # type: ignore[attr-defined]

    submodules: dict[str, types.ModuleType] = {}

    def _submodule(name: str) -> types.ModuleType:
        mod = types.ModuleType(name)
        mod.__getattr__ = _module_getattr  # type: ignore[attr-defined]
        submodules[name] = mod
        return mod

    status_codes = _submodule("robyn.status_codes")
    status_codes.HTTP_500_INTERNAL_SERVER_ERROR = 500  # type: ignore[attr-defined]
    robyn.status_codes = status_codes  # type: ignore[attr-defined]

    responses = _submodule("robyn.responses")
    robyn.responses = responses  # type: ignore[attr-defined]

    testing = _submodule("robyn.testing")
    testing.TestClient = _LazySkipClient  # type: ignore[attr-defined]
    robyn.testing = testing  # type: ignore[attr-defined]

    return robyn, submodules


def install_robyn_stub_if_missing() -> bool:
    """Install the minimal ``robyn`` stub when ``robyn`` is absent; return True if stubbed."""
    try:
        import robyn  # noqa: F401
    except ModuleNotFoundError:
        stub, submodules = _make_robyn_stub()
        sys.modules["robyn"] = stub
        sys.modules.update(submodules)
        return True
    return False


def robyn_test_client(app: Any) -> Any:
    """Return a real ``TestClient(app)``, or a lazy skip stand-in if unavailable."""
    try:
        import robyn
    except ModuleNotFoundError:  # pragma: no cover - platform without robyn
        return _LazySkipClient()
    if getattr(robyn, _STUB_MARKER, False):
        return _LazySkipClient()
    from robyn.testing import TestClient

    return TestClient(app)
