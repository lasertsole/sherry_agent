"""Session ⇄ expert bridges keep config isolation as a one-time snapshot."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from runtime import StateKey
from server.service import session_expert_snapshot as snapshot_mod
from server.service import session_from_expert as from_mod

pytestmark = [pytest.mark.unit]


def test_snapshot_reads_persisted_session_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    values = {
        StateKey.LLM_MAIN_MODEL: "gpt-test",
        StateKey.LLM_THINKING_ENABLED: "high",
        StateKey.AGENT_CONFIG: {"skills": ["alpha"], "persona_prompt": "be terse"},
    }
    monkeypatch.setattr(snapshot_mod, "read_value", lambda sid, key: values.get(key))

    expert = snapshot_mod.build_expert_snapshot("sess-1", "My expert")

    assert expert["name"] == "My expert"
    assert expert["model"] == "gpt-test"
    assert expert["thinking"] == "high"
    assert expert["skills"] == ["alpha"]
    assert expert["persona_prompt"] == "be terse"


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
