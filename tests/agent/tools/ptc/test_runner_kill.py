"""PTC runner final kill fallback degrades to a debug log on OSError."""

from __future__ import annotations

from typing import Any

import pytest

from agent.tools.ptc import runner

pytestmark = [pytest.mark.unit]


def test_kill_process_tree_logs_final_direct_kill_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A final direct-kill failure is swallowed with a debug breadcrumb."""
    messages: list[str] = []

    class _DebugRecorder:
        def debug(self, message: str, *args: object, **kwargs: object) -> None:
            messages.append(message)

    class _Proc:
        def poll(self) -> int | None:
            return None

        def kill(self) -> None:
            raise OSError("already gone")

    monkeypatch.setattr(runner, "logger", _DebugRecorder())
    monkeypatch.setattr(runner, "kill_process_tree", lambda proc, grace: "killed")

    proc: Any = _Proc()
    runner._kill_process_tree(proc)

    assert len(messages) == 1
    assert "PTC final direct kill failed" in messages[0]
