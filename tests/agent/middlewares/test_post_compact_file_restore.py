"""Post-compaction file restore reads from read_state (ZCode Layer 3 parity).

``_restore_recent_files`` re-injects the current on-disk content of the most
recently read/written files so the model after compression does not spend a turn
re-reading them. ``read_state`` (the same FileLicense registry Layer 1 uses for
unchanged-file dedup) is the single source of truth; the pre-compact transcript
is consulted only to recover reads whose license compression revoked.

Locked invariants:
- no licenses / no file tool_calls → the transcript is returned untouched;
- candidate files are injected newest-first as one internal HumanMessage;
- plan / MEMORY / persona files and files still visible in the preserved tail
  are excluded;
- each file is capped at 5K tokens and the whole injection at 50K tokens;
- a fresh ``note_read`` refreshes the license after restore;
- child sessions resolve against the ROOT session's licenses.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from agent.middlewares.summarization.compression import _restore_recent_files
from agent.tools.pub_base import read_state
from tests.agent.middlewares._typing import as_any

pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _isolated_licenses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Redirect the license DB into a per-test file and clear RAM state."""
    monkeypatch.setattr(read_state, "_LICENSE_DB_PATH", str(tmp_path / "licenses.db"))
    read_state.forget_all()
    yield
    read_state.forget_all()


def _license(
    path: Path, *, read_at: float = 1.0, source: str = "read", encoding: str = "utf-8"
) -> None:
    read_state.note_read("restore-sid", path, "rev", encoding=encoding, read_at=read_at)
    if source != "read":
        # note_overwrite does not carry read_at; emulate an overwrite candidate
        # by overwriting the stored entry directly (source is what matters here).
        with read_state._LOCK:
            entry = read_state._LICENSES.get(("restore-sid", str(path)))
            if entry is not None:
                read_state._LICENSES[("restore-sid", str(path))] = read_state.FileLicense(
                    revision=entry.revision,
                    encoding=entry.encoding,
                    source=source,
                    content_sha256=entry.content_sha256,
                    read_at=entry.read_at,
                )


def test_no_candidates_returns_transcript_untouched():
    final = [AIMessage(content="summary")]
    assert _restore_recent_files(list(final), [], "restore-sid") == final


def test_license_file_is_injected_with_fresh_content(tmp_path: Path):
    f = tmp_path / "a.py"
    f.write_text("print('fresh')\n", encoding="utf-8")
    _license(f, read_at=10.0)

    result = _restore_recent_files([AIMessage(content="summary")], [], "restore-sid")

    assert len(result) == 2
    reminder = result[0]
    assert isinstance(reminder, HumanMessage)
    assert "Post-compact file restore" in str(reminder.content)
    assert "print('fresh')" in str(reminder.content)
    metadata = as_any(reminder).metadata
    assert metadata["internal"] is True
    assert metadata["compress_exclude"] is True
    assert result[1].content == "summary"


def test_candidates_ordered_by_read_at_descending(tmp_path: Path):
    older = tmp_path / "older.py"
    newer = tmp_path / "newer.py"
    older.write_text("OLD", encoding="utf-8")
    newer.write_text("NEW", encoding="utf-8")
    _license(older, read_at=1.0)
    _license(newer, read_at=2.0)

    result = _restore_recent_files([AIMessage(content="summary")], [], "restore-sid")
    text = str(result[0].content)

    assert text.index("NEW") < text.index("OLD")


def test_at_most_five_files(tmp_path: Path):
    for i in range(8):
        f = tmp_path / f"f{i}.py"
        f.write_text(f"CONTENT_{i}", encoding="utf-8")
        _license(f, read_at=float(i))
    result = _restore_recent_files([AIMessage(content="summary")], [], "restore-sid")
    text = str(result[0].content)
    assert "CONTENT_7" in text and "CONTENT_3" in text
    assert "CONTENT_0" not in text


def test_missing_file_is_skipped():
    _license(Path("/does/not/exist.py"), read_at=5.0)
    final = [AIMessage(content="summary")]
    assert _restore_recent_files(list(final), [], "restore-sid") == final


def test_persona_and_plan_files_excluded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    memory = tmp_path / "MEMORY.md"
    normal = tmp_path / "code.py"
    memory.write_text("SECRET_MEMORY", encoding="utf-8")
    normal.write_text("NORMAL_CODE", encoding="utf-8")
    _license(memory, read_at=9.0)
    _license(normal, read_at=8.0)
    # Point the persona-file exclusion at this tmp dir.
    monkeypatch.setattr("config.path.WORKSPACE_DIR", tmp_path, raising=False)

    result = _restore_recent_files([AIMessage(content="summary")], [], "restore-sid")
    text = str(result[0].content)

    assert "SECRET_MEMORY" not in text
    assert "NORMAL_CODE" in text


def test_preserved_tail_paths_excluded(tmp_path: Path):
    f = tmp_path / "visible.py"
    f.write_text("ALREADY_VISIBLE", encoding="utf-8")
    _license(f, read_at=9.0)
    preserved = [
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "read_file",
                    "args": {"file_path": str(f)},
                    "id": "tc1",
                    "type": "tool_call",
                }
            ],
        )
    ]
    final = [AIMessage(content="summary"), *preserved]
    assert _restore_recent_files(list(final), [], "restore-sid") == final


def test_revoked_license_recovered_from_original_messages(tmp_path: Path):
    """A read whose license compression revoked is still restored."""
    f = tmp_path / "revoked.py"
    f.write_text("REVOKED_CONTENT", encoding="utf-8")
    # No license (compression already forgot it); only the pre-compact tool call remains.
    original = [
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "read_file",
                    "args": {"file_path": str(f)},
                    "id": "tc1",
                    "type": "tool_call",
                }
            ],
        )
    ]
    result = _restore_recent_files([AIMessage(content="summary")], original, "restore-sid")
    assert "REVOKED_CONTENT" in str(result[0].content)


def test_file_truncated_to_five_k_tokens(tmp_path: Path):
    f = tmp_path / "big.py"
    f.write_text("x" * 40_000, encoding="utf-8")
    _license(f, read_at=9.0)

    result = _restore_recent_files([AIMessage(content="summary")], [], "restore-sid")
    text = str(result[0].content)
    assert "truncated" in text
    # 40k ASCII chars ≈ 10k tokens, capped well below the original length.
    assert len(text) < 30_000


def test_total_budget_stops_later_files(tmp_path: Path):
    # 15 files of 40k ASCII chars each (~10k tokens before cap, ~5k after the
    # per-file cap). 15 × 5k = 75k > 50k total budget, so the oldest files are
    # dropped once the budget is exhausted. Candidates are newest-first.
    for i in range(15):
        f = tmp_path / f"t{i}.py"
        f.write_text("y" * 40_000, encoding="utf-8")
        _license(f, read_at=float(i))
    result = _restore_recent_files([AIMessage(content="summary")], [], "restore-sid")
    text = str(result[0].content)
    assert "t14.py" in text  # newest first
    assert "t0.py" not in text  # oldest dropped by total budget


def test_restore_refreshes_license_read_at(tmp_path: Path):
    f = tmp_path / "refresh.py"
    f.write_text("data", encoding="utf-8")
    _license(f, read_at=1.0)
    before = read_state.licensed("restore-sid", f)
    assert before is not None

    _restore_recent_files([AIMessage(content="summary")], [], "restore-sid")

    after = read_state.licensed("restore-sid", f)
    assert after is not None
    assert after.read_at > before.read_at


def test_child_session_uses_root_licenses(tmp_path: Path):
    f = tmp_path / "child.py"
    f.write_text("child content", encoding="utf-8")
    _license(f, read_at=5.0)
    child = "agent:restore-sid:subagent:abc123"

    result = _restore_recent_files([AIMessage(content="summary")], [], child)

    assert len(result) == 2
    assert "child content" in str(result[0].content)


def test_utf16_file_decoded_in_own_encoding_and_license_keeps_codec(tmp_path: Path):
    """A UTF-16 file is restored with its own codec, and the refreshed license
    keeps that codec so a later write_file does not silently turn it into UTF-8."""
    f = tmp_path / "utf16.py"
    f.write_bytes("print('utf16')\n".encode("utf-16"))
    _license(f, read_at=9.0, encoding="utf-16")

    result = _restore_recent_files([AIMessage(content="summary")], [], "restore-sid")

    assert "print('utf16')" in str(result[0].content)
    refreshed = read_state.licensed("restore-sid", f)
    assert refreshed is not None
    assert refreshed.encoding == "utf-16"
