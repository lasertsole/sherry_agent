"""Unit tests for the PathGuard middleware.

The fake handler stands in for a tool that does NOT call
``resolve_project_path()`` itself — proving the middleware rejects traversal
and hard-denied paths even when the tool's own gates are missing. External
paths are intentionally passed through to the tool's ``resolve_external_path()``
HITL flow.
"""

from __future__ import annotations
from tests.agent.middlewares._typing import as_any, as_runtime


import asyncio
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest

from agent.middlewares.path_guard import (
    PathGuard,
    clear_denials,
    drain_denials,
    record_denial,
)
from config.path import ROOT_DIR

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]


def _request(path: str, *, key: str = "file_path", tool: str = "fake_tool") -> ToolCallRequest:
    return ToolCallRequest(
        tool_call={"name": tool, "args": {key: path}, "id": "call-1"},
        tool=None,
        state={"session_id": "s1"},
        runtime=as_any(as_runtime(as_runtime))(None),
    )


def _ok_handler(record: list[ToolCallRequest]):
    def _handler(request: ToolCallRequest) -> ToolMessage:
        record.append(request)
        return ToolMessage(content="ran", tool_call_id="call-1", name="fake_tool")

    return _handler


class TestRejection:
    def test_rejects_absolute_system_credential_path(self):
        record: list[ToolCallRequest] = []
        result = PathGuard().wrap_tool_call(_request("/etc/passwd"), _ok_handler(record))
        assert isinstance(result, ToolMessage)
        assert result.status == "error"
        assert "PathGuard" in str(result.content)
        assert record == [], "rejected call must not reach the tool handler"

    def test_rejects_traversal_component(self):
        record: list[ToolCallRequest] = []
        result = PathGuard().wrap_tool_call(_request("../../etc/passwd"), _ok_handler(record))
        assert isinstance(result, ToolMessage) and result.status == "error"
        assert record == []

    def test_rejects_url_encoded_traversal(self):
        record: list[ToolCallRequest] = []
        result = PathGuard().wrap_tool_call(
            _request("%2e%2e/%2e%2e/etc/passwd"), _ok_handler(record)
        )
        assert isinstance(result, ToolMessage) and result.status == "error"
        assert record == []

    def test_rejects_yolo_denied_home_path(self):
        record: list[ToolCallRequest] = []
        result = PathGuard().wrap_tool_call(
            _request(str(Path.home() / ".ssh" / "id_rsa")), _ok_handler(record)
        )
        assert isinstance(result, ToolMessage) and result.status == "error"
        assert record == []

    def test_rejection_preserves_tool_call_id_and_name(self):
        record: list[ToolCallRequest] = []
        result = PathGuard().wrap_tool_call(_request("/etc/passwd"), _ok_handler(record))
        assert as_any(result).tool_call_id == "call-1"
        assert as_any(result).name == "fake_tool"

    @pytest.mark.parametrize("key", ["path", "directory", "dir"])
    def test_all_path_argument_names_are_screened(self, key: str):
        record: list[ToolCallRequest] = []
        result = PathGuard().wrap_tool_call(_request("../outside", key=key), _ok_handler(record))
        assert isinstance(result, ToolMessage) and result.status == "error"
        assert record == []


class TestPassThrough:
    def test_project_relative_path_reaches_handler(self):
        record: list[ToolCallRequest] = []
        result = PathGuard().wrap_tool_call(_request("src/main.py"), _ok_handler(record))
        assert as_any(result).content == "ran"
        assert len(record) == 1

    def test_project_absolute_path_reaches_handler(self):
        record: list[ToolCallRequest] = []
        result = PathGuard().wrap_tool_call(
            _request(str(ROOT_DIR / "src" / "main.py")), _ok_handler(record)
        )
        assert as_any(result).content == "ran"
        assert len(record) == 1

    def test_external_path_is_left_to_the_tool(self, tmp_path: Path):
        record: list[ToolCallRequest] = []
        external = str(tmp_path.resolve() / "notes.txt")
        result = PathGuard().wrap_tool_call(_request(external), _ok_handler(record))
        assert as_any(result).content == "ran", (
            "external paths go through the tool's own approval flow"
        )
        assert len(record) == 1

    def test_tilde_home_path_is_left_to_the_tool(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        record: list[ToolCallRequest] = []
        result = PathGuard().wrap_tool_call(_request("~/notes.txt"), _ok_handler(record))
        assert as_any(result).content == "ran"
        assert len(record) == 1

    def test_url_shaped_value_is_not_treated_as_a_path(self):
        record: list[ToolCallRequest] = []
        result = PathGuard().wrap_tool_call(
            _request("https://example.com/a/../b"), _ok_handler(record)
        )
        assert as_any(result).content == "ran"
        assert len(record) == 1

    def test_non_string_and_missing_args_pass(self):
        record: list[ToolCallRequest] = []
        request = ToolCallRequest(
            tool_call={"name": "fake_tool", "args": {"file_path": 42}, "id": "call-2"},
            tool=None,
            state={"session_id": "s1"},
            runtime=as_any(as_runtime(as_runtime))(None),
        )
        result = PathGuard().wrap_tool_call(request, _ok_handler(record))
        assert as_any(result).content == "ran"
        assert len(record) == 1

    def test_missing_object_never_touches_filesystem(self):
        record: list[ToolCallRequest] = []
        request = _request(str(ROOT_DIR / "no-such-file-xyz.txt"))
        result = PathGuard().wrap_tool_call(request, _ok_handler(record))
        assert as_any(result).content == "ran"
        assert len(record) == 1


class TestAsync:
    def test_awrap_rejects_without_calling_handler(self):
        record: list[ToolCallRequest] = []

        async def _handler(request: ToolCallRequest) -> ToolMessage:
            record.append(request)
            return ToolMessage(content="ran", tool_call_id="call-1", name="fake_tool")

        result = asyncio.run(PathGuard().awrap_tool_call(_request("/etc/passwd"), _handler))
        assert isinstance(result, ToolMessage) and result.status == "error"
        assert record == []

    def test_awrap_passes_normal_paths(self):
        record: list[ToolCallRequest] = []

        async def _handler(request: ToolCallRequest) -> ToolMessage:
            record.append(request)
            return ToolMessage(content="ran", tool_call_id="call-1", name="fake_tool")

        result = asyncio.run(PathGuard().awrap_tool_call(_request("src/app.py"), _handler))
        assert as_any(result).content == "ran"
        assert len(record) == 1


class TestDenialAccounting:
    """B-class patch: rejections are counted per session and surfaced at turn end.

    The tally is observability only — it must never change the reject/pass
    decision, and draining must be one-shot so the notice fires once per turn.
    """

    @pytest.fixture(autouse=True)
    def _clean(self):
        for sid in ("s1", "s-denial", ""):
            clear_denials(sid)
        yield
        for sid in ("s1", "s-denial", ""):
            clear_denials(sid)

    def test_rejected_call_records_a_denial(self):
        record: list[ToolCallRequest] = []
        PathGuard().wrap_tool_call(_request("/etc/passwd"), _ok_handler(record))

        denial = drain_denials("s1")
        assert denial is not None
        assert denial["count"] == 1
        assert "/etc/passwd" in denial["paths"]
        assert record == []

    def test_awrap_records_a_denial(self):
        async def _handler(request: ToolCallRequest) -> ToolMessage:
            return ToolMessage(content="ran", tool_call_id="call-1", name="fake_tool")

        asyncio.run(PathGuard().awrap_tool_call(_request("../../etc/passwd"), _handler))

        denial = drain_denials("s1")
        assert denial is not None and denial["count"] == 1

    def test_allowed_call_does_not_record_a_denial(self):
        record: list[ToolCallRequest] = []
        PathGuard().wrap_tool_call(_request("src/app.py"), _ok_handler(record))

        assert drain_denials("s1") is None

    def test_drain_is_one_shot(self):
        record: list[ToolCallRequest] = []
        PathGuard().wrap_tool_call(_request("/etc/passwd"), _ok_handler(record))

        assert drain_denials("s1") is not None
        assert drain_denials("s1") is None, "a drained tally must not reappear next turn"

    def test_multiple_denials_aggregate_and_dedupe_paths(self):
        record: list[ToolCallRequest] = []
        guard = PathGuard()
        for _ in range(3):
            guard.wrap_tool_call(_request("/etc/passwd"), _ok_handler(record))
        guard.wrap_tool_call(_request("../../etc/shadow"), _ok_handler(record))

        denial = drain_denials("s1")
        assert denial is not None
        assert denial["count"] == 4
        assert set(denial["paths"]) == {"/etc/passwd", "../../etc/shadow"}

    def test_empty_session_id_is_not_counted(self):
        record_denial("", "/etc/passwd")
        assert drain_denials("") is None

    def test_clear_drops_tally_without_reporting(self):
        record_denial("s-denial", "/etc/passwd")
        clear_denials("s-denial")
        assert drain_denials("s-denial") is None


@pytest.mark.asyncio
async def test_built_agent_registers_path_guard_after_tool_call_normalize(
    patched_agent_core: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent import core as agent_core
    from agent.middlewares import ToolCallNormalize, ToolGuardrails
    from agent.middlewares import specs as middleware_specs

    # The shared fixture replaces middleware classes with placeholders; the two
    # neighbours this test positions PathGuard against must be the real ones.
    # The chain is assembled from agent.middlewares.specs, so restore them there.
    monkeypatch.setattr(middleware_specs, "ToolCallNormalize", ToolCallNormalize)
    monkeypatch.setattr(middleware_specs, "ToolGuardrails", ToolGuardrails)
    captured: dict[str, Any] = {}

    def _capture(**kwargs: Any) -> Any:
        captured["middleware"] = kwargs["middleware"]
        return patched_agent_core[1]

    monkeypatch.setattr(agent_core, "create_agent", _capture)
    await agent_core.built_agent()

    names = [type(mw).__name__ for mw in captured["middleware"]]
    assert "PathGuard" in names, names
    assert names.index("PathGuard") == names.index("ToolCallNormalize") + 1, names
    assert names.index("ToolGuardrails") < names.index("PathGuard"), (
        f"PathGuard must sit inside ToolGuardrails so rejections are evaluated: {names}"
    )


def test_an_unbound_session_uses_the_configured_project_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SHERRY_PROJECT_DIR (no per-session binding) is the screening boundary.

    Regression: returning None made relative command write targets resolve
    against ROOT_DIR, so ``> project.godot`` in an env-bound session was
    rejected as writing Sherry's own source.
    """
    from agent.middlewares.path_guard import core as path_guard_core

    monkeypatch.setattr("agent.tools.pub_base.session_workspace_root", lambda _sid: None)
    monkeypatch.setattr("config.path.resolve_default_project_dir", lambda: tmp_path)

    assert path_guard_core._session_project_root(_request("project.godot")) == tmp_path


def test_a_relative_write_after_cd_to_another_repo_is_allowed() -> None:
    """`cd repo && >> app/core.py` targets that repo, not Sherry's checkout."""
    from agent.middlewares.path_guard.core import _screen_command_paths

    command = (
        "cd /home/honor/Desktop/project/global-intel-collector && cat /tmp/block.py >> app/core.py"
    )

    assert _screen_command_paths(command, ROOT_DIR, "s1") is None


def test_a_relative_write_after_cd_into_sherry_is_still_rejected() -> None:
    from agent.middlewares.path_guard.core import _screen_command_paths

    command = f"cd {ROOT_DIR} && echo x > app/core.py"
    reason = _screen_command_paths(command, ROOT_DIR, "s1")

    assert reason is not None and "sherry's own source" in reason


class TestProtectedSubpathFallback:
    """Static fallback: writes to .git/hooks, .git/config, .sherry are refused."""

    def test_redirect_to_git_hooks_is_rejected(self, tmp_path: Path):
        from agent.middlewares.path_guard.core import _screen_command_paths

        (tmp_path / ".git" / "hooks").mkdir(parents=True)
        reason = _screen_command_paths("echo x > .git/hooks/pre-commit", tmp_path, "s1")
        assert reason is not None and "protected" in reason

    def test_append_to_git_config_is_rejected(self, tmp_path: Path):
        from agent.middlewares.path_guard.core import _screen_command_paths

        (tmp_path / ".git").mkdir()
        (tmp_path / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        reason = _screen_command_paths("printf x >> .git/config", tmp_path, "s1")
        assert reason is not None and "protected" in reason

    def test_tee_into_sherry_dir_is_rejected(self, tmp_path: Path):
        from agent.middlewares.path_guard.core import _screen_command_paths

        (tmp_path / ".sherry").mkdir()
        reason = _screen_command_paths("echo x | tee .sherry/config.json", tmp_path, "s1")
        assert reason is not None and "protected" in reason

    def test_reads_and_git_metadata_writes_stay_allowed(self, tmp_path: Path):
        from agent.middlewares.path_guard.core import _screen_command_paths

        (tmp_path / ".git" / "hooks").mkdir(parents=True)
        (tmp_path / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        (tmp_path / ".sherry").mkdir()
        assert _screen_command_paths("cat .git/config", tmp_path, "s1") is None
        assert _screen_command_paths("echo x > .git/objects/tmp", tmp_path, "s1") is None
        assert _screen_command_paths("git status", tmp_path, "s1") is None
        assert _screen_command_paths("echo x > src/app.py", tmp_path, "s1") is None
        assert _screen_command_paths("git config user.name test", tmp_path, "s1") is None
