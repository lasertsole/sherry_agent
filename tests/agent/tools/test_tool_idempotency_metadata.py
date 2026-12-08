"""Action-scoped idempotency metadata for grouped read/write tools."""

from tests.agent.tools._helpers import meta
import pytest

from agent.tools.todolist.knowledge.knowledge_tool import knowledge

pytestmark = [pytest.mark.unit]


def test_knowledge_lists_only_its_read_actions_as_repeatable():
    assert meta(knowledge)["idempotent"] is False
    assert meta(knowledge)["idempotent_actions"] == ("read", "list")
    assert "write" not in meta(knowledge)["idempotent_actions"]
