"""The four middleware sync entrypoints bridge to async via pub.func.run_async.

Code-quality audit B17: the sync ``before_model`` / ``before_agent`` fallback
used ``asyncio.run`` (a disposable loop per call, which can strand cached
httpx/AsyncOpenAI clients on a closed loop). All four now use the project's
shared persistent-loop bridge ``pub.func.run_async``; this pins both the wiring
and the no-timeout contract.
"""

from __future__ import annotations

import asyncio
import inspect

import pytest

import agent.middlewares.reminder_catalog.dynamic as dynamic_mod
import agent.middlewares.subagent_completion_drain.core as drain_mod
import agent.middlewares.task_intent.core as intent_mod
import agent.middlewares.task_intent_router.core as router_mod

pytestmark = [pytest.mark.unit]

_MIDDLEWARES = (
    (dynamic_mod, "DynamicReminderMiddleware", "before_model"),
    (drain_mod, "SubagentCompletionDrainMiddleware", "before_model"),
    (intent_mod, "TaskIntentMiddleware", "before_model"),
    (router_mod, "TaskIntentRouterMiddleware", "before_agent"),
)


@pytest.mark.parametrize(("module", "name", "method"), _MIDDLEWARES)
def test_sync_fallback_uses_shared_run_async(monkeypatch, module, name, method):
    calls: list[object] = []

    def _fake_run_async(coro, *, timeout=None):
        coro.close()
        calls.append(timeout)
        return {"bridged": True}

    monkeypatch.setattr(module, "run_async", _fake_run_async)
    monkeypatch.setattr(asyncio, "run", lambda *_a, **_k: pytest.fail("must not call asyncio.run"))

    middleware = getattr(module, name)()
    assert getattr(middleware, method)({}, None) == {"bridged": True}
    assert calls == [None]


@pytest.mark.parametrize(("module", "name", "method"), _MIDDLEWARES)
def test_no_asyncio_run_remains_in_the_sync_fallback(module, name, method):
    source = inspect.getsource(getattr(getattr(module, name), method))
    assert "asyncio.run(" not in source
    assert "run_async(" in source
