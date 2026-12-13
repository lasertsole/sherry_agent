"""Functional seam: ``SHERRY_EVAL_SLIM_PROMPT`` from binding to prompt text.

The unit tests pin the two ends (the binder writes the flag; the prompt
builder honours it). This one runs the REAL binder and the REAL
``build_system_prompt`` back to back against an in-memory state store, so a
regression in either half — or in the key they share — fails here.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration]


class _DictStateDB:
    def __init__(self) -> None:
        self._states: dict[str, dict[object, object]] = {}

    def get_state(self, session_id, key, default=None):
        return self._states.get(session_id, {}).get(key, default)

    def set_state(self, session_id, key, value):
        self._states.setdefault(session_id, {})[key] = value
        return True


@pytest.fixture
def seam(tmp_path, monkeypatch):
    """Isolate the prompt inputs and replace the durable register with a dict."""
    import runtime
    from runtime.session.state_register import state_register_mem

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "AGENTS.md").write_text("AGENTS-v1", encoding="utf-8")
    monkeypatch.setattr("workspace.prompt_builder.WORKSPACE_DIR", workspace)
    monkeypatch.setattr("workspace.prompt_builder.ALL_SYSTEM_FILE_NAMES", ["AGENTS.md"])
    skill_calls: list[object] = []

    def _skills(*args, **kwargs):
        skill_calls.append(args)
        return "SKILLS-BLOCK"

    monkeypatch.setattr("workspace.prompt_builder.get_skills_text", _skills)
    fake_db = _DictStateDB()
    monkeypatch.setattr(runtime, "state_register_db", fake_db)

    from server.service.config import agent as agent_config_service
    from server.service.session import settings as session_settings_service

    def _write(session_id, key, value):
        state_register_mem.set_state(session_id, key, value)
        fake_db.set_state(session_id, key, value)

    monkeypatch.setattr(session_settings_service, "_write_value", _write)
    monkeypatch.setattr(session_settings_service, "_delete_value", lambda _sid, _key: None)
    monkeypatch.setattr(agent_config_service, "invalidate_session_prompt", lambda _sid: None)

    async def _bind(_session_id: str, _repo: Path) -> None:
        return None

    monkeypatch.setattr("evals.coding_capability.suite._bind_session", _bind)
    monkeypatch.setattr(
        "evals.coding_capability.suite._coding_preset_payload",
        lambda skills_extra=(): {"skills": ["code-wiki"]},
    )
    # Unique per test: the in-memory register is process-global and a reused id
    # would carry the previous test's flag.
    from uuid import uuid4

    return {
        "session_id": f"eval-slim-seam-{uuid4().hex}",
        "skills": skill_calls,
        "tmp": tmp_path,
    }


@pytest.mark.asyncio
async def test_slim_prompt_binding_removes_the_skill_section(seam, monkeypatch):
    from evals import external_bench
    from workspace.prompt_builder import build_system_prompt

    monkeypatch.setenv("SHERRY_EVAL_SLIM_PROMPT", "true")
    await external_bench.bind_external_session(seam["session_id"], seam["tmp"])

    prompt = build_system_prompt(session_id=seam["session_id"])

    assert seam["skills"] == []
    assert "SKILLS-BLOCK" not in prompt
    assert "## Skill References" not in prompt
    assert "## File References" in prompt
    assert "AGENTS-v1" in prompt


@pytest.mark.asyncio
async def test_without_the_switch_the_skill_section_survives(seam, monkeypatch):
    from evals import external_bench
    from workspace.prompt_builder import build_system_prompt

    monkeypatch.delenv("SHERRY_EVAL_SLIM_PROMPT", raising=False)
    await external_bench.bind_external_session(seam["session_id"], seam["tmp"])

    prompt = build_system_prompt(session_id=seam["session_id"])

    assert seam["skills"]  # the index was built
    assert "SKILLS-BLOCK" in prompt
