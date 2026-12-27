"""The write-time LSP format helper: only a LIVE server, never a cold start.

``lsp_sync.format_edited_file`` asks the ALREADY-ACQUIRED language server for
``textDocument/formatting`` and applies the edits to the file. Pinned:

* no server for the language (the LSP layer stays lazy) → 0, file untouched;
* an oversized file, an error response, a non-list result, or any transport
  failure → 0, file untouched, never an exception;
* a live client returning edits → the edits land on disk and the count returns.

The file-writing tools no longer call this helper (agent-facing LSP integration
is disabled); this test keeps the retained library helper pinned.
"""

from __future__ import annotations

from typing import Any

import pytest

import agent.tools.pub_base.lsp_sync as lsp_sync
import agent.tools.pub_base.path_utils as path_utils
from agent.tools.pub_base import read_state

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

SESSION = "s-lsp-write-format"

_EDITS = [
    {
        "range": {"start_line": 1, "start_character": 1, "end_line": 1, "end_character": 20},
        "new_text": "formatted line\n",
    },
]


class _FakeClient:
    def __init__(self, response: dict[str, Any] | None = None, *, fail: bool = False):
        self.response = response if response is not None else {"result": _EDITS}
        self.fail = fail
        self.synced: list[str] = []
        self.requested: list[tuple[str, dict]] = []

    def sync_document(self, file_path: str, content: str) -> bool:
        self.synced.append(file_path)
        return True

    def request(self, method: str, params: dict, timeout: float | None = None) -> dict:
        if self.fail:
            raise OSError("dead pipe")
        self.requested.append((method, params))
        return self.response


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    monkeypatch.setattr(path_utils, "ROOT_DIR", root)
    monkeypatch.setenv("SHERRY_PROJECT_DIR", str(root))

    from runtime import state_register_mem

    monkeypatch.setattr(state_register_mem, "_states", {})
    state_register_mem.clear_session(SESSION)
    read_state.forget_all()
    yield root
    read_state.forget_all()


def _patch_client(monkeypatch, client: _FakeClient | None):
    monkeypatch.setattr(lsp_sync, "_client_for", lambda file_path, session_id: ("ts", client))


class TestFormatEditedFile:
    def test_no_server_leaves_the_file_alone(self, project, monkeypatch):
        target = project / "app.ts"
        target.write_text("const x = 1\n", encoding="utf-8")
        _patch_client(monkeypatch, None)
        assert lsp_sync.format_edited_file(str(target), SESSION) == 0
        assert target.read_text(encoding="utf-8") == "const x = 1\n"

    def test_live_client_edits_land_on_disk(self, project, monkeypatch):
        target = project / "app.ts"
        target.write_text("const x   =    1\n", encoding="utf-8")
        _patch_client(monkeypatch, _FakeClient())
        applied = lsp_sync.format_edited_file(str(target), SESSION)
        assert applied == 1
        assert target.read_text(encoding="utf-8") == "formatted line\n"

    def test_an_error_response_is_a_no_op(self, project, monkeypatch):
        target = project / "app.ts"
        target.write_text("const x = 1\n", encoding="utf-8")
        _patch_client(monkeypatch, _FakeClient({"error": {"message": "unsupported"}}))
        assert lsp_sync.format_edited_file(str(target), SESSION) == 0
        assert target.read_text(encoding="utf-8") == "const x = 1\n"

    def test_a_transport_failure_is_a_no_op(self, project, monkeypatch):
        target = project / "app.ts"
        target.write_text("const x = 1\n", encoding="utf-8")
        _patch_client(monkeypatch, _FakeClient(fail=True))
        assert lsp_sync.format_edited_file(str(target), SESSION) == 0
        assert target.read_text(encoding="utf-8") == "const x = 1\n"

    def test_an_oversized_file_is_skipped(self, project, monkeypatch):
        target = project / "app.ts"
        target.write_text("x" * 10, encoding="utf-8")
        _patch_client(monkeypatch, _FakeClient())
        monkeypatch.setitem(lsp_sync.LSP, "lsp_max_file_bytes", 5)
        assert lsp_sync.format_edited_file(str(target), SESSION) == 0
        assert target.read_text(encoding="utf-8") == "x" * 10

    def test_a_non_list_result_is_a_no_op(self, project, monkeypatch):
        target = project / "app.ts"
        target.write_text("const x = 1\n", encoding="utf-8")
        _patch_client(monkeypatch, _FakeClient({"result": None}))
        assert lsp_sync.format_edited_file(str(target), SESSION) == 0
