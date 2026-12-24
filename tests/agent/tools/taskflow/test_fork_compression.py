"""Fork-only compression snapshot cache for TaskFlow branch fan-out."""

from __future__ import annotations

import asyncio

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from agent.tools.taskflow.tools import _dispatch, _fork_snapshot
from runtime import StateKey, state_register_mem

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]


@pytest.fixture(autouse=True)
def _clean_fork_cache():
    _fork_snapshot.clear_all_fork_snapshots()
    yield
    _fork_snapshot.clear_all_fork_snapshots()


class _FakeSummarizer:
    def __init__(self, *, fail: bool = False) -> None:
        self._model = object()
        self.fail = fail
        self.calls: list[dict] = []

    async def _aapply_compression_under_lock(self, request, session_id):
        self.calls.append(
            {
                "session_id": session_id,
                "state_messages": list(request.state["messages"]),
                "messages": list(request.messages),
            }
        )
        if self.fail:
            raise RuntimeError("compression failed")
        summary = HumanMessage(
            content="[CONTEXT COMPACTION — REFERENCE ONLY] fork summary",
            additional_kwargs={"lc_source": "summarization"},
        )
        return request.override(messages=[summary, *list(request.messages)[-1:]])


def _patch_parent_messages(monkeypatch: pytest.MonkeyPatch, messages: list):
    calls: list[tuple[str, bool]] = []

    async def fake_build(parent_session_key, *, skip_inherited_marks=False, fork_turn_num=None):
        calls.append((parent_session_key, bool(skip_inherited_marks)))
        return list(messages)

    monkeypatch.setattr("agent.fork.build_fork_messages", fake_build)
    return calls


def _patch_summarizer(monkeypatch: pytest.MonkeyPatch, fake: _FakeSummarizer):
    monkeypatch.setattr(_fork_snapshot, "_build_fork_summarizer", lambda _key: fake)


def _large_messages() -> list:
    return [
        HumanMessage(content="question " + "x" * 4000),
        AIMessage(content="answer " + "y" * 4000),
    ]


@pytest.mark.asyncio
async def test_fork_compress_first_makes_snapshot_and_child_gets_it(monkeypatch):
    parent = "agent:main:subagent:parent-first"
    parent_messages = _large_messages()
    build_calls = _patch_parent_messages(monkeypatch, parent_messages)
    fake = _FakeSummarizer()
    _patch_summarizer(monkeypatch, fake)

    assert await _fork_snapshot.prepare_fork_snapshot(parent, context_window=1000, max_output=None)

    assert build_calls == [(parent, True)]
    assert len(fake.calls) == 1
    assert fake.calls[0]["session_id"] == parent
    assert [m.content for m in fake.calls[0]["state_messages"]] == [
        m.content for m in parent_messages
    ]

    inherited = await _fork_snapshot.get_branch_fork_messages(parent)
    assert [m.content for m in inherited] == [
        "[CONTEXT COMPACTION — REFERENCE ONLY] fork summary",
        parent_messages[-1].content,
    ]
    # The predecessor's messages are never rewritten by snapshot preparation.
    assert [m.content for m in parent_messages] == [m.content for m in _large_messages()]


@pytest.mark.asyncio
async def test_fork_safe_no_compress_below_threshold(monkeypatch):
    parent = "agent:main:subagent:parent-light"
    parent_messages = [HumanMessage(content="short question"), AIMessage(content="short answer")]
    _patch_parent_messages(monkeypatch, parent_messages)
    fake = _FakeSummarizer()
    _patch_summarizer(monkeypatch, fake)

    assert not await _fork_snapshot.prepare_fork_snapshot(
        parent, context_window=100_000, max_output=8000
    )
    assert fake.calls == []
    assert await _fork_snapshot.get_branch_fork_messages(parent) == parent_messages


@pytest.mark.asyncio
async def test_fork_uses_current_context_tokens_not_cumulative_usage(monkeypatch):
    parent = "agent:main:subagent:parent-cumulative"
    parent_messages = [HumanMessage(content="short question"), AIMessage(content="short answer")]
    _patch_parent_messages(monkeypatch, parent_messages)
    fake = _FakeSummarizer()
    _patch_summarizer(monkeypatch, fake)
    # Cumulative billed tokens are huge, but the inherited message list is small.
    state_register_mem.set_state(parent, StateKey.TOKEN_BUDGET_INPUT_USED, 5_000_000)
    try:
        assert not await _fork_snapshot.prepare_fork_snapshot(
            parent, context_window=100_000, max_output=8000
        )
    finally:
        state_register_mem.clear_session(parent)
    assert fake.calls == []


@pytest.mark.asyncio
async def test_fork_compress_once_reuses_snapshot_for_all_branches(monkeypatch):
    parent = "agent:main:subagent:parent-many"
    build_calls = _patch_parent_messages(monkeypatch, _large_messages())
    fake = _FakeSummarizer()
    _patch_summarizer(monkeypatch, fake)

    results = await asyncio.gather(
        *(
            _fork_snapshot.prepare_fork_snapshot(parent, context_window=1000, max_output=None)
            for _ in range(3)
        )
    )

    assert results == [True, True, True]
    assert len(fake.calls) == 1
    assert len(build_calls) == 1

    first = await _fork_snapshot.get_branch_fork_messages(parent)
    second = await _fork_snapshot.get_branch_fork_messages(parent)
    assert [m.content for m in first] == [m.content for m in second]
    # Branch-local mutation (e.g. persistence markers) must not leak between branches.
    first[0].content = "mutated by branch"
    first[0].additional_kwargs["_db_persisted"] = True
    first.append(HumanMessage(content="branch only"))
    fresh = await _fork_snapshot.get_branch_fork_messages(parent)
    assert fresh[0].content != "mutated by branch"
    assert not fresh[0].additional_kwargs.get("_db_persisted")
    assert len(fresh) == 2


def test_fork_threshold_dynamic():
    assert _fork_snapshot._fork_compression_threshold(128_000, 8000) == 76_800
    assert _fork_snapshot._fork_compression_threshold(200_000, 8000) == 120_000
    assert _fork_snapshot._fork_compression_threshold(200_000, 16_000) == 120_000
    assert _fork_snapshot._fork_compression_threshold(128_000, None) == 76_800
    assert _fork_snapshot._fork_compression_threshold(0, 8000) == 0
    # Extreme output caps leave no input budget: clamp to 1 (with a warning).
    assert _fork_snapshot._fork_compression_threshold(128_000, 64_000) == 1


@pytest.mark.asyncio
async def test_fork_threshold_for_window_max_output_used_by_prepare(monkeypatch):
    parent = "agent:main:subagent:parent-window"
    _patch_parent_messages(monkeypatch, _large_messages())
    fake = _FakeSummarizer()
    _patch_summarizer(monkeypatch, fake)

    # 1000 window / 400 output -> min(600, 200) = 200; current tokens are above it.
    assert await _fork_snapshot.prepare_fork_snapshot(parent, context_window=1000, max_output=400)
    assert len(fake.calls) == 1
    # Unknown window -> no compression (fail-open).
    other = "agent:main:subagent:parent-unknown-window"
    _fork_snapshot.clear_fork_snapshot(parent)
    _patch_parent_messages(monkeypatch, _large_messages())
    fake2 = _FakeSummarizer()
    _patch_summarizer(monkeypatch, fake2)
    assert not await _fork_snapshot.prepare_fork_snapshot(other, context_window=0, max_output=8000)
    assert fake2.calls == []


@pytest.mark.asyncio
async def test_fork_compress_failopen_uses_raw_parent_messages(monkeypatch):
    parent = "agent:main:subagent:parent-failopen"
    parent_messages = _large_messages()
    _patch_parent_messages(monkeypatch, parent_messages)
    fake = _FakeSummarizer(fail=True)
    _patch_summarizer(monkeypatch, fake)

    assert not await _fork_snapshot.prepare_fork_snapshot(
        parent, context_window=1000, max_output=None
    )
    assert await _fork_snapshot.get_branch_fork_messages(parent) == parent_messages

    async def broken_read(*_args, **_kwargs):
        raise RuntimeError("checkpoint unavailable")

    monkeypatch.setattr("agent.fork.build_fork_messages", broken_read)
    other = "agent:main:subagent:parent-broken-read"
    assert not await _fork_snapshot.prepare_fork_snapshot(
        other, context_window=1000, max_output=None
    )


@pytest.mark.asyncio
async def test_fork_parent_context_unchanged_and_cache_clear(monkeypatch):
    parent = "agent:main:subagent:parent-unchanged"
    parent_messages = _large_messages()
    original_contents = [m.content for m in parent_messages]
    _patch_parent_messages(monkeypatch, parent_messages)
    fake = _FakeSummarizer()
    _patch_summarizer(monkeypatch, fake)

    assert await _fork_snapshot.prepare_fork_snapshot(parent, context_window=1000, max_output=None)
    assert [m.content for m in parent_messages] == original_contents

    assert _fork_snapshot.clear_fork_snapshot(parent) is True
    # After clearing, branches fall back to the raw parent read.
    assert await _fork_snapshot.get_branch_fork_messages(parent) == parent_messages
    assert _fork_snapshot.clear_fork_snapshot(parent) is False


@pytest.mark.asyncio
async def test_dispatch_prepares_snapshot_once_before_branch_spawn(monkeypatch):
    parent = "agent:main:subagent:parent-dispatch"
    steps = [
        {
            "step_id": "a",
            "task": "A",
            "depends_on": [],
            "status": "done",
            "chain_id": "chain:a",
            "chain_position": "tail",
            "child_session_key": parent,
        },
        {
            "step_id": "b",
            "task": "B",
            "depends_on": ["a"],
            "status": "blocked",
            "chain_id": "chain:b",
            "chain_position": "head",
        },
        {
            "step_id": "c",
            "task": "C",
            "depends_on": ["a"],
            "status": "blocked",
            "chain_id": "chain:c",
            "chain_position": "head",
        },
    ]
    _patch_parent_messages(monkeypatch, _large_messages())
    fake = _FakeSummarizer()
    _patch_summarizer(monkeypatch, fake)
    monkeypatch.setattr(_dispatch, "_fork_context_window", lambda _key: 1000)
    monkeypatch.setattr(_dispatch, "_fork_max_output", lambda _key: None)

    spawned: list[dict] = []
    keys = iter(["agent:main:subagent:b", "agent:main:subagent:c"])

    async def fake_dispatch(task, requester_session_key, **kwargs):
        spawned.append({"task": task, **kwargs})
        return next(keys)

    monkeypatch.setattr(_dispatch, "dispatch_child", fake_dispatch)

    for step_id in ("b", "c"):
        step = next(s for s in steps if s["step_id"] == step_id)
        await _dispatch.dispatch_taskflow_step(
            task=step["task"],
            step=step,
            steps=steps,
            state={"chain_session_keys": {}},
            requester_session_key="agent:main:session:main",
            flow_id="flow-fork",
        )

    assert len(spawned) == 2
    assert all(call["fork_from_session_key"] == parent for call in spawned)
    # Two branch dispatches share one compressed snapshot: one compression only.
    assert len(fake.calls) == 1


@pytest.mark.asyncio
async def test_subagent_cleanup_clears_cached_fork_snapshot(monkeypatch):
    import context_engine

    import agent.tools.subagent.session.cleanup as cleanup_mod

    parent = "agent:main:subagent:parent-cleanup"
    _fork_snapshot._CACHE.put(parent, [HumanMessage(content="snapshot")])

    class _Bus:
        async def publish_internal(self, _msg) -> None:
            return None

    monkeypatch.setattr(context_engine, "delete_messages_by_session", lambda _sid: 1)
    monkeypatch.setattr(cleanup_mod, "get_event_bus", lambda: _Bus())

    await cleanup_mod.delete_subagent_session_for_cleanup(parent)

    assert _fork_snapshot._CACHE.has(parent) is False


def test_resolve_fork_context_window_reads_session_model_override():
    key = "agent:main:subagent:context-window-test"
    state_register_mem.set_state(
        key,
        StateKey.LLM_MAIN_MODEL,
        {"model": "test-model", "context_window": 64_000},
    )
    try:
        assert _fork_snapshot.resolve_fork_context_window(key) == 64_000
    finally:
        state_register_mem.clear_session(key)


def test_resolve_fork_max_output_prefers_child_cap_then_process_default(monkeypatch):
    from types import SimpleNamespace

    child_key = "agent:main:subagent:output-cap-test"
    state_register_mem.set_state(
        child_key,
        StateKey.EXPERT_CONFIG_OVERRIDE,
        {"max_output_tokens": 16_384},
    )
    try:
        assert _fork_snapshot.resolve_fork_max_output(child_key) == 16_384
    finally:
        state_register_mem.clear_session(child_key)

    run_key = "agent:main:subagent:run-output-cap-test"
    run = SimpleNamespace(generation=1, max_output_tokens=12_288, execution=None)
    monkeypatch.setattr(
        "agent.tools.subagent.registry.queries.find_runs_by_child_session_key",
        lambda _key: [run],
    )
    assert _fork_snapshot.resolve_fork_max_output(run_key) == 12_288

    monkeypatch.setattr(
        "agent.tools.subagent.registry.queries.find_runs_by_child_session_key",
        lambda _key: [],
    )
    monkeypatch.setattr("models.LLMs.main_llm.get_max_output_tokens", lambda: 8192)
    assert _fork_snapshot.resolve_fork_max_output(run_key) == 8192


def test_build_fork_summarizer_matches_parent_session_model(monkeypatch):
    sentinel_model = object()
    monkeypatch.setattr(
        "agent.middlewares.summarization.background_scaffold._build_session_model",
        lambda session_id: sentinel_model,
    )
    monkeypatch.setattr("models.LLMs.main_llm.max_tokens", 131_072)

    summarizer = _fork_snapshot._build_fork_summarizer("agent:main:subagent:parent-model")

    assert summarizer._model is sentinel_model
    assert summarizer._session_context_window("agent:main:subagent:parent-model") == 131_072
