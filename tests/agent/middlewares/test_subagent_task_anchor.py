"""The child task message survives compression as a re-injected anchor.

The task no longer lives in the child's SystemMessage (it rides in the initial
HumanMessage so chained steps can append like user turns), so compression must
re-insert the tagged task message whenever summarization drops it.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest
from langchain.agents.middleware import ModelRequest
from langchain_core.messages import AIMessage, AnyMessage, BaseMessage, HumanMessage

from agent.middlewares.summarization.compression import _inject_subagent_task_anchor
from agent.middlewares.summarization.core import Summarization
from tests.agent.middlewares._typing import as_any, as_state

pytestmark = [pytest.mark.unit]

_SESSION = "agent:main:subagent:task-anchor-test"
_TASK = "TASK-ANCHOR-HEAD\n" + ("requirement detail " * 200) + "\nTASK-ANCHOR-TAIL"


def _task_message() -> HumanMessage:
    return HumanMessage(
        content=_TASK,
        metadata={"origin": "user", "subagent_task": True},
        id="task-1",
    )


class _StubModel:
    _llm_type = "fake"

    def invoke(self, prompt, config=None):
        return SimpleNamespace(
            text="Summary: the child explored the repository and made progress on the task."
        )

    async def ainvoke(self, prompt, config=None):
        return self.invoke(prompt, config)


def test_dropped_task_is_reinserted_in_full_after_the_summary_pair():
    task = _task_message()
    summary_pair: list[BaseMessage] = [
        HumanMessage(
            content="What did we do so far?", additional_kwargs={"lc_source": "summarization"}
        ),
        AIMessage(content="summary body", additional_kwargs={"lc_source": "summarization"}),
    ]
    preserved = [AIMessage(content="recent step")]
    final = [*summary_pair, *preserved]

    result = _inject_subagent_task_anchor(final, [task, *preserved])

    assert result[2] is task
    assert len(result) == 4
    assert result[2].content == _TASK
    assert result[3] is preserved[0]
    assert getattr(result[2], "metadata", {}).get("subagent_task") is True


def test_preserved_task_is_not_duplicated():
    task = _task_message()
    final: list[BaseMessage] = [AIMessage(content="summary"), task]

    assert _inject_subagent_task_anchor(final, [task]) is final


def test_non_child_messages_are_untouched():
    final: list[BaseMessage] = [AIMessage(content="summary")]
    assert _inject_subagent_task_anchor(final, [HumanMessage(content="hello")]) is final


def test_compression_pipeline_reinjects_the_task_anchor():
    task = _task_message()
    history: list[BaseMessage] = [
        task,
        AIMessage(content="explored"),
        AIMessage(content="more work"),
    ]
    mw = Summarization(
        model=_StubModel(),
        trigger=[("tokens", 10)],
        main_llm_context_window=1000,
        need_update_system_prompt=False,
    )
    mw._compress_last_turn = True
    mw._fire_compression_reviews = lambda *_args, **_kwargs: None

    def _cutoff(messages: list[BaseMessage], session_id: str = "") -> int:
        return 1

    mw._determine_cutoff = _cutoff

    request = ModelRequest(
        model=as_any(mw._model),
        messages=cast("list[AnyMessage]", history),
        state=as_state({"session_id": _SESSION, "messages": history}),
    )

    compressed = mw._apply_compression_under_lock(request, _SESSION)
    contents = [str(message.content) for message in compressed.messages]

    assert any("Summary" in text for text in contents)
    assert _TASK in contents
    anchor = next(
        message
        for message in compressed.messages
        if (getattr(message, "metadata", None) or {}).get("subagent_task")
    )
    assert anchor.content == _TASK
    # summary pair (2) first, then the re-injected task anchor, then preserved tail
    assert compressed.messages.index(anchor) == 2
