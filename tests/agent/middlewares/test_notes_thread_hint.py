"""Post-compaction notes thread hint (Codex notes parity).

Covers the 4 KB helper, recency ordering, duplicate replacement, fail-open
behaviour, and both compression paths (sync + async).
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from langchain.agents.middleware import ModelRequest
from langchain_core.messages import AIMessage, AnyMessage, BaseMessage, HumanMessage

from agent.middlewares.summarization.compression import (
    _MAX_THREAD_HINT_BYTES,
    _NOTES_HINT_PREFIX,
    _restore_notes_thread_hint,
)
from agent.middlewares.summarization.core import Summarization
from tests.agent.middlewares._typing import as_any, as_state

pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _isolated_app_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from config import path as config_path

    monkeypatch.setattr(config_path, "APP_HOME", tmp_path)


class _StubModel:
    _llm_type = "fake"

    def invoke(self, prompt, config=None):  # noqa: ARG002
        return SimpleNamespace(
            text="Summary: the subagent explored the repository and made progress on the task."
        )

    async def ainvoke(self, prompt, config=None):  # noqa: ARG002
        return self.invoke(prompt, config)


def _write_note(session_id: str, rel: str, content: str) -> Path:
    from agent.tools.plan_notes.path import plan_notes_dir

    target = plan_notes_dir(session_id) / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def _summary_pair() -> list[BaseMessage]:
    return [
        HumanMessage(
            content="What did we do so far?",
            additional_kwargs={"lc_source": "summarization"},
        ),
        AIMessage(
            content="summary body",
            additional_kwargs={"lc_source": "summarization"},
        ),
    ]


def test_no_notes_returns_the_same_list():
    final = [*_summary_pair(), AIMessage(content="recent")]
    assert _restore_notes_thread_hint(final, "no-notes") is final


def test_hint_is_inserted_after_summary_pair_newest_first():
    sid = "hint-order"
    older = _write_note(sid, "older.md", "OLD-FINDING")
    newer = _write_note(sid, "dir/newer.md", "NEW-FINDING")
    os.utime(older, (100, 100))
    os.utime(newer, (200, 200))
    preserved = AIMessage(content="recent step")

    result = _restore_notes_thread_hint([*_summary_pair(), preserved], sid)

    assert len(result) == 4
    hint = result[2]
    assert isinstance(hint, HumanMessage)
    assert str(hint.content).startswith(_NOTES_HINT_PREFIX)
    text = str(hint.content)
    assert "### dir/newer.md\nNEW-FINDING" in text
    assert "### older.md\nOLD-FINDING" in text
    assert text.index("dir/newer.md") < text.index("older.md")
    metadata = as_any(hint).metadata
    assert metadata["internal"] is True
    assert metadata["origin"] == "internal"
    assert metadata["notes_thread_hint"] is True
    assert result[3] is preserved


def test_hint_is_capped_to_4kb_and_valid_utf8():
    sid = "hint-size"
    big = _write_note(sid, "big.md", "汉" * 3000)
    other = _write_note(sid, "other.md", "SHOULD-NOT-APPEAR")
    os.utime(other, (100, 100))
    os.utime(big, (200, 200))

    result = _restore_notes_thread_hint(_summary_pair(), sid)

    hint = result[2]
    body = str(hint.content)[len(_NOTES_HINT_PREFIX) :]
    encoded = body.encode("utf-8")
    assert len(encoded) <= _MAX_THREAD_HINT_BYTES
    assert "SHOULD-NOT-APPEAR" not in body
    assert body.startswith("### big.md\n")
    # Truncation cut on a character boundary, so decoding back is lossless.
    assert encoded.decode("utf-8") == body


def test_existing_hint_is_replaced_not_duplicated():
    sid = "hint-replace"
    note = _write_note(sid, "a.md", "OLD")
    first = _restore_notes_thread_hint(_summary_pair(), sid)
    assert (
        sum(_NOTES_HINT_PREFIX in str(m.content) for m in first if isinstance(m, BaseMessage)) == 1
    )

    note.write_text("NEW", encoding="utf-8")
    second = _restore_notes_thread_hint(first, sid)

    hints = [m for m in second if getattr(m, "metadata", {}).get("notes_thread_hint") is True]
    assert len(hints) == 1
    assert "NEW" in str(hints[0].content)
    assert "OLD" not in str(hints[0].content)


def test_empty_files_are_skipped_and_unreadable_is_fail_open(monkeypatch):
    sid = "hint-empty"
    _write_note(sid, "empty.md", "")
    final = _summary_pair()
    assert _restore_notes_thread_hint(final, sid) is final

    import agent.tools.plan_notes.path as notes_path

    monkeypatch.setattr(
        notes_path, "plan_notes_dir", lambda _sid: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    assert _restore_notes_thread_hint(final, sid) is final


def _pipeline_middleware() -> Summarization:
    mw = Summarization(
        model=_StubModel(),
        trigger=[("tokens", 10)],
        main_llm_context_window=1000,
        need_update_system_prompt=False,
    )
    mw._compress_last_turn = True
    mw._fire_compression_reviews = lambda *_args, **_kwargs: None
    mw._determine_cutoff = lambda messages, session_id="": 1
    return mw


def _request(messages: list[BaseMessage], session_id: str) -> ModelRequest:
    mw = _pipeline_middleware()
    return ModelRequest(
        model=as_any(mw._model),
        messages=cast("list[AnyMessage]", messages),
        state=as_state({"session_id": session_id, "messages": messages}),
    )


def test_sync_compression_pipeline_injects_the_hint():
    sid = "hint-sync"
    _write_note(sid, "findings.md", "SYNC-NOTE")
    history: list[BaseMessage] = [
        HumanMessage(content="explore the repo"),
        AIMessage(content="explored"),
        AIMessage(content="more work"),
    ]
    mw = _pipeline_middleware()

    compressed = mw._apply_compression_under_lock(_request(history, sid), sid)
    contents = [str(m.content) for m in compressed.messages]

    assert any("Summary" in text for text in contents)
    hint = next(
        m
        for m in compressed.messages
        if getattr(m, "metadata", {}).get("notes_thread_hint") is True
    )
    assert "SYNC-NOTE" in str(hint.content)


@pytest.mark.asyncio
async def test_async_compression_pipeline_injects_the_hint():
    sid = "hint-async"
    _write_note(sid, "findings.md", "ASYNC-NOTE")
    history: list[BaseMessage] = [
        HumanMessage(content="explore the repo"),
        AIMessage(content="explored"),
        AIMessage(content="more work"),
    ]
    mw = _pipeline_middleware()

    compressed = await mw._aapply_compression_under_lock(_request(history, sid), sid)
    hint = next(
        m
        for m in compressed.messages
        if getattr(m, "metadata", {}).get("notes_thread_hint") is True
    )
    assert "ASYNC-NOTE" in str(hint.content)
