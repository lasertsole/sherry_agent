"""Creating a session from an expert keeps config isolation as a one-time snapshot."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from runtime import StateKey
from server.service.session import from_expert as from_mod

pytestmark = [pytest.mark.unit]


def test_from_expert_dual_writes_binding_and_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import agent.tools.expert_registry as registry

    monkeypatch.setattr(registry, "EXPERTS_DIR", tmp_path / "experts")
    monkeypatch.setattr(
        registry, "expert_skills_dir", lambda name: tmp_path / "experts_skills" / name
    )
    registry.save_expert(
        registry.ExpertConfig(
            name="researcher",
            persona_prompt="You are a researcher.",
            model="gpt-test",
            thinking="medium",
            skills=["alpha"],
            iteration_budget=42,
        )
    )
    # State values are heterogeneous (str, dict, …) — this spy records them all.
    written: dict[str, tuple[str, Any]] = {}
    monkeypatch.setattr(
        from_mod, "write_value", lambda sid, key, value: written.__setitem__(key, (sid, value))
    )

    result = from_mod.create_session_from_expert("researcher", session_id="sess-new")

    assert result["session_id"] == "sess-new"
    assert written[StateKey.EXPERT_ID] == ("sess-new", "researcher")
    assert written[StateKey.AGENT_CONFIG][1]["skills"] == ["alpha"]
    assert written[StateKey.EXPERT_CONFIG_OVERRIDE][1]["iteration_budget"] == 42
