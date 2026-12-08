"""Post-compaction file restore reads the root-scoped state_register list.

``_restore_recent_files`` re-injects the current on-disk content of files that
were recently touched, so the model after compression does not have to spend a
turn re-reading them. The injected message carries ``compress_exclude`` so a
later compression pass does not summarize the reminder itself.

Locked invariants:
- no recorded paths → the transcript is returned untouched;
- recorded paths that still exist on disk are injected as one HumanMessage
  ahead of the transcript, with the original content;
- missing files are skipped without failing the restore;
- the injected message is marked internal + compress_exclude;
- a child session id still resolves against the ROOT list (the tracking side
  writes there), so the child's own compression works too.
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from agent.middlewares.summarization.compression import _restore_recent_files
from runtime import state_register_mem
from tests.agent.middlewares._typing import as_any

pytestmark = [pytest.mark.unit]

_KEY = "_recent_file_paths"


@pytest.fixture()
def clean_state(request: pytest.FixtureRequest):
    sid = "restore-" + request.node.name[:32]
    yield sid
    state_register_mem.clear_session(sid)


def test_no_recorded_paths_returns_transcript_untouched(clean_state: str):
    final = [AIMessage(content="summary")]
    assert _restore_recent_files(list(final), [], clean_state) == final


def test_recorded_file_is_injected_with_current_content(clean_state: str, tmp_path):
    f = tmp_path / "a.py"
    f.write_text("print('current')\n", encoding="utf-8")
    state_register_mem.set_state(clean_state, _KEY, [str(f)])

    result = _restore_recent_files([AIMessage(content="summary")], [], clean_state)

    assert len(result) == 2
    reminder = result[0]
    assert isinstance(reminder, HumanMessage)
    assert "Post-compact file restore" in str(reminder.content)
    assert "print('current')" in str(reminder.content)
    metadata = as_any(reminder).metadata
    assert metadata["internal"] is True
    assert metadata["compress_exclude"] is True
    assert result[1].content == "summary"


def test_missing_file_is_skipped(clean_state: str):
    state_register_mem.set_state(clean_state, _KEY, ["/does/not/exist.py"])
    final = [AIMessage(content="summary")]
    assert _restore_recent_files(list(final), [], clean_state) == final


def test_child_session_reads_root_list(clean_state: str, tmp_path):
    f = tmp_path / "child.py"
    f.write_text("child content", encoding="utf-8")
    # Tracking writes to root; compression passes the child id.
    state_register_mem.set_state(clean_state, _KEY, [str(f)])
    child = f"agent:{clean_state}:subagent:abc123"

    result = _restore_recent_files([AIMessage(content="summary")], [], child)

    assert len(result) == 2
    assert "child content" in str(result[0].content)
