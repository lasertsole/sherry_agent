"""Direct contract tests for the agent-side provider seams and wrapper registry.

Code-quality audit T9 noted that ``agent/prompt_data_provider.py`` and
``agent/skill_write_provider.py`` had no direct test file (they are only
exercised indirectly from workspace/curator tests). These tests pin the
forwarding contract of each thin assembly seam so a renamed target or a broken
call-time import fails close to its source.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent import prompt_data_provider as pdp
from agent import skill_write_provider as swp
from agent.wrapper import registry as gw
from runtime import data_provider

pytestmark = pytest.mark.unit


def test_register_prompt_provider_installs_the_agent_seam() -> None:
    pdp.register_prompt_data_provider()
    assert isinstance(data_provider.get_prompt_data_provider(), pdp.AgentPromptDataProvider)


def test_register_skill_write_provider_installs_the_agent_seam() -> None:
    swp.register_skill_write_provider()
    assert isinstance(data_provider.get_skill_write_provider(), swp.AgentSkillWriteProvider)


def test_prompt_provider_forwards_todos_and_key(monkeypatch: pytest.MonkeyPatch) -> None:
    import agent.tools.todolist.registry.store_sqlite as todo_store
    import agent.tools.taskflow.tools._shared as shared

    monkeypatch.setattr(todo_store, "get_todos_sync", lambda sid: [{"todo_id": sid}])
    monkeypatch.setattr(shared, "requester_session_key", lambda sid: f"key:{sid}")

    provider = pdp.AgentPromptDataProvider()
    assert provider.get_todos("s1") == [{"todo_id": "s1"}]
    assert provider.requester_session_key("s1") == "key:s1"


def test_prompt_provider_forwards_memory_index_when_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent.tools.memory import memory_store

    monkeypatch.setattr(memory_store, "format_index_for_system_prompt", None, raising=False)
    assert pdp.AgentPromptDataProvider().format_memory_index_for_system_prompt("user") is None


def test_prompt_provider_forwards_memory_index_when_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent.tools.memory import memory_store

    monkeypatch.setattr(
        memory_store, "format_index_for_system_prompt", lambda target: f"[{target}]"
    )
    assert pdp.AgentPromptDataProvider().format_memory_index_for_system_prompt("user") == "[user]"


def test_skill_provider_forwards_create_and_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    import agent.tools.skill_tools.skill_manage as sm

    monkeypatch.setattr(
        sm, "_create_skill", lambda name, content: {"name": name, "len": len(content)}
    )
    monkeypatch.setattr(sm, "_UMBRELLA_SKILL_CHAR_TARGET", 1234)

    provider = swp.AgentSkillWriteProvider()
    assert provider.create_skill("demo", "hello") == {"name": "demo", "len": 5}
    assert provider.umbrella_skill_char_target() == 1234


def test_skill_provider_forwards_split(monkeypatch: pytest.MonkeyPatch) -> None:
    import agent.tools.skill_tools.skill_manage as sm

    monkeypatch.setattr(
        sm,
        "split_oversized_skill",
        lambda main, target, files=None: (main[:target], {"rest": main[target:]}),
    )
    body, extra = swp.AgentSkillWriteProvider().split_oversized_skill("abcdef", 2)
    assert body == "ab"
    assert extra == {"rest": "cdef"}


def test_wrapper_registry_defaults_and_reset() -> None:
    assert gw._GRAPH_WRAPPER_FACTORIES == list(gw._DEFAULT_GRAPH_WRAPPER_FACTORIES)
    seen: list[Any] = []

    def factory(inner: Any) -> Any:
        seen.append(inner)
        return inner

    try:
        gw.register_graph_wrapper(factory, position=0)
        assert gw._GRAPH_WRAPPER_FACTORIES[0] is factory
        gw.unregister_graph_wrapper(factory)
        assert factory not in gw._GRAPH_WRAPPER_FACTORIES
    finally:
        gw.reset_graph_wrappers()
    assert gw._GRAPH_WRAPPER_FACTORIES == list(gw._DEFAULT_GRAPH_WRAPPER_FACTORIES)
