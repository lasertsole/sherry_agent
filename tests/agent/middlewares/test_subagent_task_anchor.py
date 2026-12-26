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

from agent.middlewares.summarization.task_anchor import (
    _inject_current_subagent_task_snapshot,
    _inject_subagent_task_anchor,
)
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


def _summary_pair() -> list[BaseMessage]:
    return [
        HumanMessage(
            content="What did we do so far?", additional_kwargs={"lc_source": "summarization"}
        ),
        AIMessage(content="summary body", additional_kwargs={"lc_source": "summarization"}),
    ]


def _set_current_task(
    *,
    run_id: str,
    task_text: str,
    flow_id: str = "",
    step_id: str = "",
) -> None:
    from runtime import StateKey, state_register_mem

    state_register_mem.set_state(
        _SESSION,
        StateKey.SUBAGENT_CURRENT_TASK,
        {
            "run_id": run_id,
            "flow_id": flow_id,
            "step_id": step_id,
            "task_text": task_text,
            "chars": len(task_text),
        },
    )


def _clear_current_task() -> None:
    from runtime import StateKey, state_register_mem

    state_register_mem.delete_state(_SESSION, StateKey.SUBAGENT_CURRENT_TASK)


def test_current_state_snapshot_restores_current_run_not_older_anchor(
    monkeypatch: pytest.MonkeyPatch,
):
    _set_current_task(
        run_id="run-2",
        task_text="CURRENT STEP2 TASK\n## Modification Boundary\n- src/a.py",
        flow_id="flow-1",
        step_id="step-2",
    )
    try:
        old_task = HumanMessage(
            content="OLD STEP1 TASK",
            metadata={
                "origin": "user",
                "subagent_task": True,
                "task_run_id": "run-1",
                "task_flow_id": "flow-1",
                "task_step_id": "step-1",
            },
        )
        tail = [AIMessage(content="recent step")]
        final = [*_summary_pair(), *tail]

        result = _inject_current_subagent_task_snapshot(final, [old_task, *tail], _SESSION)

        assert result[2].content == "CURRENT STEP2 TASK\n## Modification Boundary\n- src/a.py"
        meta = result[2].metadata
        assert meta == {
            "origin": "user",
            "subagent_task": True,
            "task_snapshot": True,
            "task_run_id": "run-2",
            "task_flow_id": "flow-1",
            "task_step_id": "step-2",
        }
        assert all("OLD STEP1 TASK" not in str(m.content) for m in result)
        assert result[3] is tail[0]
    finally:
        _clear_current_task()


def test_current_original_anchor_in_preserved_tail_is_not_duplicated(
    monkeypatch: pytest.MonkeyPatch,
):
    current = HumanMessage(
        content="CURRENT TASK",
        metadata={
            "origin": "user",
            "subagent_task": True,
            "task_run_id": "run-2",
            "task_flow_id": "flow-1",
            "task_step_id": "step-2",
        },
    )
    _set_current_task(
        run_id="run-2",
        task_text="CURRENT TASK",
        flow_id="flow-1",
        step_id="step-2",
    )
    try:
        final: list[BaseMessage] = [*_summary_pair(), current, AIMessage(content="tail")]

        result = _inject_current_subagent_task_snapshot(final, final, _SESSION)

        assert result is final
        assert (
            sum(1 for m in result if (getattr(m, "metadata", None) or {}).get("subagent_task")) == 1
        )
    finally:
        _clear_current_task()


def test_non_taskflow_snapshot_has_empty_flow_and_step(monkeypatch: pytest.MonkeyPatch):
    _set_current_task(run_id="plain-run", task_text="DIRECT SUBAGENT TASK")
    try:
        result = _inject_current_subagent_task_snapshot(
            _summary_pair(), [HumanMessage(content="legacy")], _SESSION
        )

        assert result[2].content == "DIRECT SUBAGENT TASK"
        meta = result[2].metadata
        assert meta["task_run_id"] == "plain-run"
        assert meta["task_flow_id"] == ""
        assert meta["task_step_id"] == ""
        assert meta.get("task_snapshot") is True
    finally:
        _clear_current_task()


def test_fallback_without_state_uses_latest_task_anchor(monkeypatch: pytest.MonkeyPatch):
    _clear_current_task()
    old = HumanMessage(
        content="OLD STEP1 TASK",
        metadata={"origin": "user", "subagent_task": True, "task_run_id": "run-1"},
    )
    new = HumanMessage(
        content="NEW STEP2 TASK",
        metadata={"origin": "user", "subagent_task": True, "task_run_id": "run-2"},
    )
    final = [*_summary_pair()]

    result = _inject_current_subagent_task_snapshot(final, [old, new], _SESSION)

    assert result[2].content == "NEW STEP2 TASK"
    assert result[2] is new


@pytest.mark.asyncio
async def test_async_compression_rebuilds_current_task_snapshot(monkeypatch: pytest.MonkeyPatch):
    task_text = "CURRENT ASYNC TASK\n## Input parameters\n{}"
    _set_current_task(
        run_id="run-2",
        task_text=task_text,
        flow_id="flow-1",
        step_id="step-2",
    )
    try:
        old_task = HumanMessage(
            content="OLD STEP1 TASK",
            metadata={
                "origin": "user",
                "subagent_task": True,
                "task_run_id": "run-1",
                "task_flow_id": "flow-1",
                "task_step_id": "step-1",
            },
        )
        history: list[BaseMessage] = [old_task, AIMessage(content="work")]
        mw = Summarization(
            model=_StubModel(),
            trigger=[("tokens", 10)],
            main_llm_context_window=1000,
            need_update_system_prompt=False,
        )
        mw._compress_last_turn = True
        mw._fire_compression_reviews = lambda *_args, **_kwargs: None
        mw._determine_cutoff = lambda messages, session_id="": len(messages)

        request = ModelRequest(
            model=as_any(mw._model),
            messages=cast("list[AnyMessage]", history),
            state=as_state({"session_id": _SESSION, "messages": history}),
        )

        compressed = await mw._aapply_compression_under_lock(request, _SESSION)

        anchors = [
            m
            for m in compressed.messages
            if (getattr(m, "metadata", None) or {}).get("subagent_task")
        ]
        assert [m.content for m in anchors] == [task_text]
        assert anchors[0].metadata.get("task_snapshot") is True
        assert anchors[0].metadata.get("task_run_id") == "run-2"
    finally:
        _clear_current_task()


def test_sync_compression_rebuilds_current_task_snapshot(monkeypatch: pytest.MonkeyPatch):
    task_text = "CURRENT SYNC TASK\n## Expected Evidence Chain\n1. proof"
    _set_current_task(
        run_id="run-2",
        task_text=task_text,
        flow_id="flow-1",
        step_id="step-2",
    )
    try:
        old_task = HumanMessage(
            content="OLD STEP1 TASK",
            metadata={
                "origin": "user",
                "subagent_task": True,
                "task_run_id": "run-1",
                "task_flow_id": "flow-1",
                "task_step_id": "step-1",
            },
        )
        history: list[BaseMessage] = [old_task, AIMessage(content="work")]
        mw = Summarization(
            model=_StubModel(),
            trigger=[("tokens", 10)],
            main_llm_context_window=1000,
            need_update_system_prompt=False,
        )
        mw._compress_last_turn = True
        mw._fire_compression_reviews = lambda *_args, **_kwargs: None
        mw._determine_cutoff = lambda messages, session_id="": len(messages)

        request = ModelRequest(
            model=as_any(mw._model),
            messages=cast("list[AnyMessage]", history),
            state=as_state({"session_id": _SESSION, "messages": history}),
        )

        compressed = mw._apply_compression_under_lock(request, _SESSION)

        anchors = [
            m
            for m in compressed.messages
            if (getattr(m, "metadata", None) or {}).get("subagent_task")
        ]
        assert [m.content for m in anchors] == [task_text]
        assert anchors[0].metadata.get("task_snapshot") is True
        assert anchors[0].metadata.get("task_run_id") == "run-2"
        assert compressed.messages.index(anchors[0]) == 2
    finally:
        _clear_current_task()


def test_old_preserved_anchor_stays_history_and_current_snapshot_is_inserted(
    monkeypatch: pytest.MonkeyPatch,
):
    _set_current_task(
        run_id="run-2",
        task_text="CURRENT TASK",
        flow_id="flow-1",
        step_id="step-2",
    )
    try:
        old = HumanMessage(
            content="OLD STEP1 TASK",
            metadata={
                "origin": "user",
                "subagent_task": True,
                "task_run_id": "run-1",
                "task_flow_id": "flow-1",
                "task_step_id": "step-1",
            },
        )
        tail = [AIMessage(content="old history")]
        final: list[BaseMessage] = [*_summary_pair(), old, *tail]

        result = _inject_current_subagent_task_snapshot(final, final, _SESSION)

        assert result[2].content == "CURRENT TASK"
        assert result[2].metadata.get("task_snapshot") is True
        assert result[2].metadata.get("task_run_id") == "run-2"
        assert result[3] is old
        assert result[3].content == "OLD STEP1 TASK"
        assert result[4] is tail[0]
    finally:
        _clear_current_task()
