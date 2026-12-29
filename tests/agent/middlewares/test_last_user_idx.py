"""last_user_idx uses the shared is_user_message classifier.

The compression path used to find the last ``HumanMessage`` with a bare
``isinstance``. Reminders, file-restore notices and injected carriers are also
``HumanMessage`` but were never typed by a human, so they must not drive the
cutoff clamp that protects the final user turn.
"""

from langchain_core.messages import AIMessage, HumanMessage

import agent.middlewares.summarization.core as summarization_module


class _StubModel:
    _llm_type = "fake"

    def __init__(self):
        self.calls = []

    def invoke(self, prompt, config=None):
        self.calls.append(prompt)
        return None

    async def ainvoke(self, prompt, config=None):
        self.calls.append(prompt)
        return None


def _mw():
    return summarization_module.Summarization(
        model=_StubModel(),
        trigger=[("tokens", 80000)],
        keep=("messages", 10),
        main_llm_context_window=8000,
        need_update_system_prompt=False,
    )


def _cutoff(messages):
    """Force a cutoff beyond every index so the last_user_idx clamp is visible."""
    mw = _mw()
    mw._adjust_for_orphan_pairs = lambda msgs, cutoff: len(msgs)
    return mw._determine_cutoff(messages)


def test_last_user_idx_clamps_to_real_user_message():
    messages = [
        HumanMessage(content="notice", metadata={"origin": "system_reminder"}),
        HumanMessage(content="real", metadata={"origin": "user"}),
        AIMessage(content="ok"),
    ]
    assert _cutoff(messages) == 1


def test_last_user_idx_ignores_reminder_human_message():
    messages = [
        HumanMessage(content="notice", metadata={"origin": "taskflow_stall"}),
        AIMessage(content="ok"),
    ]
    assert _cutoff(messages) == len(messages)


def test_last_user_idx_ignores_file_restore_message():
    messages = [
        HumanMessage(content="[Post-compact file restore]", metadata={"internal": True}),
        AIMessage(content="ok"),
    ]
    assert _cutoff(messages) == len(messages)


def test_last_user_idx_ignores_injected_carriers():
    messages = [
        HumanMessage(content="task", metadata={"origin": "task_intent"}),
        HumanMessage(content="cron", metadata={"origin": "cron"}),
        AIMessage(content="ok"),
    ]
    assert _cutoff(messages) == len(messages)


def test_last_user_idx_skipped_when_compressing_last_turn():
    mw = _mw()
    mw._compress_last_turn = True
    mw._adjust_for_orphan_pairs = lambda msgs, cutoff: len(msgs)
    messages = [
        HumanMessage(content="real", metadata={"origin": "user"}),
        AIMessage(content="ok"),
    ]
    assert mw._determine_cutoff(messages) == len(messages)
