"""Provider-stall recovery: a dead keep-alive is reset before reuse."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

pytestmark = [pytest.mark.recovery, pytest.mark.unit, pytest.mark.timeout(60)]


@pytest.mark.asyncio
async def test_a_stalled_provider_client_is_reset(recovery_recorder) -> None:
    from agent.tools.subagent.spawn.lifecycle import reset_child_provider_client

    class _Model:
        def __init__(self) -> None:
            self.calls = 0

        async def reset_async_client(self) -> bool:
            self.calls += 1
            return True

    model = _Model()
    child = SimpleNamespace(_sherry_model=model)

    await reset_child_provider_client(child)

    assert model.calls == 1
    recovery_recorder.cover(
        "backend.provider.stall_reset_client",
        layer="backend",
        fault="provider timeout/stall leaves a dead keep-alive client",
        expected="reset_async_client is called before the next turn",
    )
