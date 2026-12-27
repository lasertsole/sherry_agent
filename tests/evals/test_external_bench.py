"""Hermetic tests for the container-backed benchmark bridge.

These cover the parts that decide a verdict before Docker is involved: pytest
summary parsing, DeepSWE reward parsing, and the ``terminal`` tool swap. No
Docker, no model, no network.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, cast

import pytest

from evals import external_bench

pytestmark = [pytest.mark.unit]

_PASS_OUTPUT = """\
tests/test_outputs.py::test_hello PASSED
============================ short test summary info =============================
PASSED tests/test_outputs.py::test_hello
1 passed in 0.01s
"""

_FAIL_OUTPUT = """\
============================ short test summary info =============================
FAILED tests/test_x.py::test_a - assert 1 == 2
PASSED tests/test_x.py::test_b
XFAIL tests/test_x.py::test_c
"""


def test_parse_pytest_output_passing():
    parsed = external_bench.parse_pytest_output(_PASS_OUTPUT)

    assert parsed == {"test_hello": "PASSED"}
    assert external_bench.pytest_resolved(parsed)


def test_parse_pytest_output_failure_and_nonpassing_states():
    parsed = external_bench.parse_pytest_output(_FAIL_OUTPUT)

    assert parsed == {
        "test_a": "FAILED",
        "test_b": "PASSED",
        "test_c": "XFAIL",
    }
    assert not external_bench.pytest_resolved(parsed)


def test_parse_pytest_output_without_summary_is_none():
    """A runner that never reached pytest must not be vacuously resolved."""
    assert external_bench.parse_pytest_output("bash: pytest: not found") is None
    assert not external_bench.pytest_resolved(None)
    assert not external_bench.pytest_resolved({})


def test_parse_pytest_output_strips_ansi_codes():
    parsed = external_bench.parse_pytest_output(
        "= short test summary info =\n\x1b[32mPASSED\x1b[0m tests/test_a.py::test_ok\n"
    )

    assert parsed == {"test_ok": "PASSED"}


def test_parse_pytest_output_reads_all_summaries():
    """run-tests.sh may invoke pytest twice; both summaries judge the task."""
    output = (
        "= short test summary info =\n"
        "FAILED tests/test_a.py::test_a\n"
        "= short test summary info =\n"
        "PASSED tests/test_b.py::test_b\n"
    )

    parsed = external_bench.parse_pytest_output(output)

    assert parsed == {"test_a": "FAILED", "test_b": "PASSED"}
    assert not external_bench.pytest_resolved(parsed)


def test_read_reward_json_and_text(tmp_path: Path):
    good = tmp_path / "good"
    good.mkdir()
    (good / "reward.json").write_text(
        json.dumps({"reward": 1, "f2p": 3, "p2p": 4}), encoding="utf-8"
    )
    payload = external_bench.read_reward(good)
    assert payload is not None and external_bench.reward_resolved(payload)

    zero = tmp_path / "zero"
    zero.mkdir()
    (zero / "reward.json").write_text(json.dumps({"reward": 0}), encoding="utf-8")
    assert not external_bench.reward_resolved(external_bench.read_reward(zero))

    crash = tmp_path / "crash"
    crash.mkdir()
    (crash / "reward.txt").write_text("-1\n", encoding="utf-8")
    payload = external_bench.read_reward(crash)
    assert payload is not None and not external_bench.reward_resolved(payload)

    assert external_bench.read_reward(tmp_path / "missing") is None


def test_docker_available_reports_missing_cli(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(external_bench.shutil, "which", lambda _name: None)

    ok, detail = external_bench.docker_available()

    assert not ok
    assert "not on PATH" in detail


def test_bridge_tool_replaces_terminal(monkeypatch: pytest.MonkeyPatch):
    """The model-facing tool keeps its name/schema; execution is redirected."""
    import agent.core as core
    from agent.tools.terminal import SafeShellTool

    class FakeBridge:
        def exec(self, command: str, *, timeout: float = 300.0) -> str:
            return f"exec:{command}:{timeout:.0f}"

        async def aexec(self, command: str, *, timeout: float = 300.0) -> str:
            return f"aexec:{command}:{timeout:.0f}"

    original = core._tools
    original_tool = SafeShellTool()
    core._tools = [original_tool]
    try:
        # The bridge is duck-typed through exec/aexec only; cast the test double
        # at the DockerBridge boundary.
        external_bench.install_terminal_bridge(cast("Any", FakeBridge()))
        tool = core.get_agent_tools()[0]

        assert tool is not original_tool
        assert tool.name == "terminal"
        # BaseTool.args_schema is a union of type[BaseModel]/dict/None; the
        # concrete terminal tool carries a Pydantic input class.
        assert cast("Any", tool.args_schema).__name__ == "SafeShellInput"
        assert tool.metadata == {"idempotent": False, "side_effect_scope": "system"}
        assert tool.invoke({"commands": ["echo hi", "pwd"]}) == "exec:echo hi && pwd:120"
    finally:
        core._tools = original


class _PythonCapableBridge:
    """Bridge double: reports a container interpreter and echoes exec commands."""

    container = "cid"
    host_workdir = "/tmp/eval/work"
    container_workdir = "/tmp/eval/work"

    def __init__(self, *, python: str | None = "python3") -> None:
        self.python = python

    def exec(self, command: str, *, timeout: float = 300.0) -> str:
        if "command -v python" in command:
            return f"PY={self.python or 'none'}\n"
        return f"exec:{command}"

    async def aexec(self, command: str, *, timeout: float = 300.0) -> str:
        return f"aexec:{command}"


def test_bridge_adds_a_container_python_repl(monkeypatch: pytest.MonkeyPatch):
    """A container with Python gets a python_repl that runs THERE, not on the host."""
    import agent.core as core
    from agent.tools.terminal import SafeShellTool

    original = core._tools
    core._tools = [SafeShellTool()]
    try:
        external_bench.install_terminal_bridge(cast("Any", _PythonCapableBridge()))
        tools = {tool.name: tool for tool in core.get_agent_tools()}

        repl = tools["python_repl"]
        assert cast("Any", repl.args_schema).__name__ == "PythonReplInput"
        assert getattr(repl, "python_bin") == "python3"
        metadata = repl.metadata or {}
        assert metadata["side_effect_scope"] == "system"
        assert "exec:python3 -c" in repl.invoke({"query": "print(1)"})
    finally:
        core._tools = original


def test_bridge_records_verification_evidence(monkeypatch: pytest.MonkeyPatch):
    """The bridge must mirror product evidence accounting for terminal/repl calls."""
    import agent.core as core
    from agent.tools.terminal import SafeShellTool

    calls: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        external_bench,
        "_record_bridge_evidence",
        lambda command, result, session_id, run_manager: calls.append(
            (command, result, session_id)
        ),
    )
    original = core._tools
    core._tools = [SafeShellTool()]
    try:
        external_bench.install_terminal_bridge(cast("Any", _PythonCapableBridge()))
        tools = {tool.name: tool for tool in core.get_agent_tools()}
        tools["terminal"]._run(["pytest -q"], run_manager=None, session_id="sess-eval")
        tools["python_repl"]._run("print(1)", run_manager=None, session_id="sess-eval")
    finally:
        core._tools = original

    assert calls[0][0] == "pytest -q"
    assert calls[0][1].startswith("exec:")
    assert calls[0][2] == "sess-eval"
    assert calls[1][0] == "print(1)"
    assert calls[1][1].startswith("exec:python3 -c")
    assert calls[1][2] == "sess-eval"


def test_record_bridge_evidence_forwards_to_recorder(monkeypatch: pytest.MonkeyPatch):
    captured: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        "agent.tools.pub_base.evidence_recorder.record_verification_evidence",
        lambda command, result, session_id: captured.append((command, result, session_id)),
    )
    monkeypatch.setattr("agent.tools.terminal._record_shell_writes", lambda _session_id: None)

    external_bench._record_bridge_evidence("pytest -q", "1 passed", "sess-eval", None)

    assert captured == [("pytest -q", "1 passed", "sess-eval")]


def test_bridge_removes_python_repl_when_the_container_has_none(monkeypatch: pytest.MonkeyPatch):
    """No interpreter in the image: the host tool must not survive the swap."""
    import agent.core as core
    from agent.tools.terminal import SafeShellTool

    original = core._tools
    core._tools = [SafeShellTool()]
    try:
        external_bench.install_terminal_bridge(cast("Any", _PythonCapableBridge(python=None)))

        assert "python_repl" not in [tool.name for tool in core.get_agent_tools()]
    finally:
        core._tools = original


def test_child_tool_build_swaps_the_host_python_repl(monkeypatch: pytest.MonkeyPatch):
    """Step children build their own list: a host python_repl would stay behind."""
    from langchain_core.tools import BaseTool

    import agent.tools as agent_tools
    from agent.tools.terminal import SafeShellTool

    class _HostRepl(BaseTool):
        name: str = "python_repl"
        description: str = "host tool"

        def _run(self, query: str, **kwargs: object) -> str:
            return "host"

    monkeypatch.setattr(
        agent_tools, "build_main_tools", lambda *args, **kwargs: [SafeShellTool(), _HostRepl()]
    )
    external_bench.install_terminal_bridge(cast("Any", _PythonCapableBridge()))

    built = agent_tools.build_main_tools()
    repl = next(tool for tool in built if tool.name == "python_repl")

    assert not isinstance(repl, _HostRepl)
    assert getattr(repl, "python_bin") == "python3"
    assert cast("Any", repl.args_schema).__name__ == "PythonReplInput"


def test_localize_instruction_maps_container_paths():
    host = Path("/tmp/eval/work")

    text = external_bench.localize_instruction(
        "Write /app/hello.txt and ls /app; /application stays.", host, "/app"
    )

    assert str(host) in text
    assert "/app/hello.txt" not in text
    assert "/application stays" in text
    assert "/foo/app/x" == external_bench.localize_instruction("/foo/app/x", host, "/app")
    assert external_bench.localize_instruction("/app", host, "/app") == str(host)


def test_normalize_task_instruction_replaces_conflicting_commit_boilerplate():
    text = (
        "Fix the demo bug.\n\n"
        "IMPORTANT: Please work on this in a new branch from main and "
        "commit everything when you are done.\n"
    )

    normalized = external_bench.normalize_task_instruction(text)

    assert "Fix the demo bug." in normalized
    assert "new branch from main" not in normalized
    assert "commit everything" not in normalized
    assert "uncommitted" in normalized
    assert "working-tree diff" in normalized


def test_normalize_task_instruction_leaves_an_unrelated_task_unchanged():
    text = "Implement a git commit --amend wrapper.\n"

    assert external_bench.normalize_task_instruction(text) == text


def test_image_tag_and_container_name_are_docker_safe():
    tag = external_bench.image_tag("terminal-bench", "Hello World/Task", "abc123")

    assert tag.startswith("sherry-eval-terminal-bench-")
    assert " " not in tag and "/" not in tag

    name = external_bench.container_name("deepswe", "a/b c")
    assert " " not in name and "/" not in name


def test_create_container_command_shape(monkeypatch: pytest.MonkeyPatch):
    recorded: list[list[str]] = []

    def fake_docker(args: list[str], *, timeout: float = 120.0) -> external_bench.CommandResult:
        recorded.append(args)
        return external_bench.CommandResult(0, "container-id\n")

    monkeypatch.setattr(external_bench, "_docker", fake_docker)

    cid = external_bench.create_container(
        "image:tag",
        "sherry-eval-test",
        workdir="/w",
        mounts=(("/host/tree", "/w"),),
        network="none",
        env={"TEST_DIR": "/tests"},
    )

    assert cid == "container-id"
    args = recorded[0]
    assert args[:5] == ["run", "-d", "--name", "sherry-eval-test", "--label"]
    assert "/host/tree:/w" in args
    assert args[-3:] == ["image:tag", "-c", "sleep 2147483647"]
    assert "-e" in args and "TEST_DIR=/tests" in args
    assert "--network" in args and "none" in args


def test_inject_ripgrep_copies_and_verifies(monkeypatch: pytest.MonkeyPatch):
    calls: list[list[str]] = []

    def fake_docker(args: list[str], *, timeout: float = 120.0) -> external_bench.CommandResult:
        calls.append(args)
        if args[0] == "exec" and args[-1] == "--version":
            return external_bench.CommandResult(0, "ripgrep 15.2.0 (rev e89fff89ac)\n")
        return external_bench.CommandResult(0, "")

    monkeypatch.setattr(external_bench, "_docker", fake_docker)
    monkeypatch.setattr(
        external_bench.shutil, "which", lambda name: "/host/bin/rg" if name == "rg" else None
    )

    external_bench._inject_ripgrep("cid")

    assert calls[0] == ["cp", "/host/bin/rg", "cid:/usr/local/bin/rg"]
    assert calls[1] == ["exec", "cid", "/usr/local/bin/rg", "--version"]


def test_inject_ripgrep_removes_a_broken_copy(monkeypatch: pytest.MonkeyPatch):
    calls: list[list[str]] = []

    def fake_docker(args: list[str], *, timeout: float = 120.0) -> external_bench.CommandResult:
        calls.append(args)
        if args[0] == "exec" and args[-1] == "--version":
            return external_bench.CommandResult(126, "cannot execute binary file")
        return external_bench.CommandResult(0, "")

    monkeypatch.setattr(external_bench, "_docker", fake_docker)
    monkeypatch.setattr(external_bench.shutil, "which", lambda name: "/host/bin/rg")

    external_bench._inject_ripgrep("cid")

    assert calls[-1] == ["exec", "cid", "rm", "-f", "/usr/local/bin/rg"]


def test_inject_ripgrep_can_be_disabled(monkeypatch: pytest.MonkeyPatch):
    calls: list[list[str]] = []
    monkeypatch.setattr(
        external_bench, "_docker", lambda args, *, timeout=120.0: calls.append(args)
    )
    monkeypatch.setenv("SHERRY_EVAL_INJECT_RG", "0")

    external_bench._inject_ripgrep("cid")

    assert calls == []


def _fake_docker(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "docker"
    script.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$@" > "$DOCKER_ARGS_FILE"\n'
        "echo fake-stdout\n"
        "echo fake-stderr >&2\n"
        "exit 0\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return bin_dir


@pytest.mark.skipif(os.name == "nt", reason="the fake docker is a POSIX shell script")
def test_bridge_exec_sends_the_persistent_shell_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    bin_dir = _fake_docker(tmp_path)
    args_file = tmp_path / "args.txt"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("DOCKER_ARGS_FILE", str(args_file))
    bridge = external_bench.DockerBridge("cid", host_workdir=Path("/host/tree"))

    output = bridge.exec("echo hi", timeout=5)

    assert "fake-stdout" in output and "fake-stderr" in output
    args = args_file.read_text(encoding="utf-8")
    assert "exec\n" in args
    assert "-w\n/host/tree\ncid\n/bin/bash\n-lc\n" in args
    assert "echo hi" in args
    assert "sleep 5" in args
    assert "export -p" in args


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="the fake docker is a POSIX shell script")
async def test_bridge_aexec_uses_the_async_process_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    bin_dir = _fake_docker(tmp_path)
    args_file = tmp_path / "args.txt"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("DOCKER_ARGS_FILE", str(args_file))
    bridge = external_bench.DockerBridge("cid", host_workdir=Path("/host/tree"))

    output = await bridge.aexec("echo hi", timeout=5)

    assert "fake-stdout" in output and "fake-stderr" in output
    assert "echo hi" in args_file.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_bind_external_session_accepts_the_skills_only_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The preset payload no longer has a ``tools`` key (build-time contract)."""
    from evals.coding_capability import suite as harness
    from server.service.config import agent as agent_config_service
    from server.service.session import settings as session_settings_service

    written: dict = {}

    async def _bind(_session_id: str, _repo: Path) -> None:
        return None

    monkeypatch.setattr(harness, "_bind_session", _bind)
    monkeypatch.setattr(
        harness, "_coding_preset_payload", lambda skills_extra=(): {"skills": ["code-wiki"]}
    )
    monkeypatch.setattr(agent_config_service, "invalidate_session_prompt", lambda _sid: None)
    monkeypatch.setattr(
        session_settings_service, "_write_value", lambda _sid, key, value: written.update(value)
    )
    monkeypatch.setattr(session_settings_service, "_delete_value", lambda _sid, _key: None)

    payload = await external_bench.bind_external_session("eval-session", tmp_path)

    assert payload == {"skills": ["code-wiki"]}
    assert written == {"skills": ["code-wiki"]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("env_value", "expected"),
    [("true", True), ("1", True), ("yes", True), ("", False), ("false", False)],
)
async def test_bind_external_session_writes_the_slim_prompt_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env_value: str, expected: bool
):
    """``SHERRY_EVAL_SLIM_PROMPT`` marks the session before the prompt rebuild."""
    from evals.coding_capability import suite as harness
    from runtime.session.state_keys import StateKey
    from server.service.config import agent as agent_config_service
    from server.service.session import settings as session_settings_service

    writes: list[tuple[object, object]] = []

    async def _bind(_session_id: str, _repo: Path) -> None:
        return None

    monkeypatch.setattr(harness, "_bind_session", _bind)
    monkeypatch.setattr(
        harness, "_coding_preset_payload", lambda skills_extra=(): {"skills": ["code-wiki"]}
    )
    monkeypatch.setattr(agent_config_service, "invalidate_session_prompt", lambda _sid: None)
    monkeypatch.setattr(
        session_settings_service,
        "_write_value",
        lambda _sid, key, value: writes.append((key, value)),
    )
    monkeypatch.setattr(session_settings_service, "_delete_value", lambda _sid, _key: None)
    monkeypatch.setenv("SHERRY_EVAL_SLIM_PROMPT", env_value)

    await external_bench.bind_external_session("eval-slim", tmp_path)

    flag_writes = [value for key, value in writes if key == StateKey.WORKSPACE_SKIP_SKILLS]
    if expected:
        assert flag_writes == [True]
        # Written BEFORE the prompt invalidation, so the first build sees it.
        assert writes[-1] == (StateKey.WORKSPACE_SKIP_SKILLS, True)
    else:
        assert flag_writes == []


def test_coding_preset_payload_unions_extra_skills(monkeypatch: pytest.MonkeyPatch):
    """A skill-eval reuse arm must be able to name the skill it extracted."""
    from evals.coding_capability import suite as harness

    monkeypatch.setattr(
        "skills.loader.skills_catalog",
        lambda *args, **kwargs: [{"name": "code-wiki"}, {"name": "learned-x"}],
    )

    payload = harness._coding_preset_payload(["learned-x"])

    assert payload == {"skills": ["code-wiki", "learned-x"]}


def test_bridge_translates_the_host_resolved_rg_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hint quoting the venv rg path must execute the injected container copy."""
    monkeypatch.setattr(external_bench, "_host_rg_path", lambda: "/home/u/repo/.venv/bin/rg")
    bridge = external_bench.DockerBridge("cid", host_workdir=Path("/host/tree"))

    assert bridge._translate("/home/u/repo/.venv/bin/rg -n foo .") == "/usr/local/bin/rg -n foo ."
    assert bridge._translate("rg -n foo /host/tree") == "rg -n foo /host/tree"
