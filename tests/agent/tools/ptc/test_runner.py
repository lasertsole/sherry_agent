"""Integration tests for the PTC execution runner (real child process + RPC)."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from pydantic import BaseModel

from agent.tools.ptc import runner
from agent.tools.ptc.runner import run_ptc
from config.features import PTC

pytestmark = [pytest.mark.integration, pytest.mark.timeout(60)]


class _NoopBackend:
    """A usable backend double: these tests cover the runner, not sandbox policy."""

    def wrap(
        self,
        cmd: list[str],
        env: dict,
        writable_roots: list | None = None,
        *,
        allow_network: bool = False,
    ) -> tuple[list[str], dict]:
        return list(cmd), env


@pytest.fixture(autouse=True)
def _usable_sandbox(monkeypatch: pytest.MonkeyPatch) -> None:
    """AUTO without a backend now REFUSES (H3); runner mechanics need one usable."""
    monkeypatch.setattr(runner, "get_backend", lambda _policy: _NoopBackend())


def _config(**overrides) -> dict:
    cfg = dict(PTC)
    cfg.update(overrides)
    return cfg


class _ReadInput(BaseModel):
    file_path: str


class _FakeReadTool:
    name = "read_file"
    tool_call_schema = _ReadInput
    metadata: dict = {}

    def __init__(self, result=None) -> None:
        self.calls = 0
        self._result = result if result is not None else {"content": "hello"}

    async def ainvoke(self, args, config=None):
        self.calls += 1
        return self._result


def _run(code: str, cfg: dict, tools_map=None) -> dict:
    tools_map = tools_map if tools_map is not None else {"read_file": _FakeReadTool()}
    raw = asyncio.run(run_ptc(code, tools_map, "agent:executor:subagent:z", cfg))
    return json.loads(raw)


def test_end_to_end_tool_call() -> None:
    tool = _FakeReadTool()
    result = _run(
        "from sherry_tools import read_file\ndata = read_file('x.txt')\nprint(data['content'])\n",
        _config(),
        {"read_file": tool},
    )
    assert result["status"] == "ok"
    assert result["tool_calls_made"] == 1
    assert tool.calls == 1
    assert result["output"].strip() == "hello"


def test_restricted_builtins_block_open() -> None:
    result = _run("open('/etc/passwd')\n", _config())
    assert result["status"] == "error"
    assert "name 'open' is not defined" in result["error"]


def test_introspection_escape_is_refused_before_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    def _never_spawn(*args, **kwargs):
        raise AssertionError("a refused script must never spawn a child")

    monkeypatch.setattr(runner.subprocess, "Popen", _never_spawn)

    result = _run("print(().__class__.__base__.__subclasses__())\n", _config())
    assert result["status"] == "error"
    assert "not allowed in restricted code" in result["error"]
    assert "attribute access" in result["error"]


def test_introspection_helpers_are_not_in_restricted_builtins() -> None:
    result = _run("print(getattr(1, 'real'))\n", _config())
    assert result["status"] == "error"
    assert "name 'getattr' is not defined" in result["error"]


def test_import_allowlist_blocks_os_but_allows_sherry_tools() -> None:
    blocked = _run("import os\nprint(os.getcwd())\n", _config())
    assert blocked["status"] == "error"
    assert "not allowed in PTC" in blocked["error"]

    allowed = _run(
        "import json\nfrom sherry_tools import read_file\nprint(json.dumps(read_file('x')))\n",
        _config(),
    )
    assert allowed["status"] == "ok"


def test_timeout_kills_child() -> None:
    started = time.time()
    result = _run("import time\ntime.sleep(30)\n", _config(ptc_timeout_seconds=1))
    elapsed = time.time() - started
    assert result["status"] == "timeout"
    assert result["exit_code"] != 0
    assert elapsed < 15


def test_stdout_truncation() -> None:
    result = _run("print('A' * 4000)\n", _config(ptc_max_stdout_bytes=40))
    assert result["status"] == "ok"
    assert result["output"].startswith("A" * 40)
    assert "truncated" in result["output"]


def test_call_budget_exceeded_terminates() -> None:
    code = (
        "from sherry_tools import read_file\nread_file('a')\nread_file('b')\nprint('unreachable')\n"
    )
    result = _run(code, _config(ptc_max_tool_calls=1))
    assert result["status"] == "budget_exceeded"
    assert result["tool_calls_made"] == 1


def test_env_scrub_removes_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    """The child env builder strips secrets regardless of host sandbox shims.

    Asserting on ``build_child_env`` directly keeps the test hermetic: on hosts
    where ``_resolve_sandboxed_argv`` wraps the child in a sandbox shim, the
    shim's own Popen carries the ambient environment and is not the builder's
    scrubbed env under test.
    """
    monkeypatch.setenv("FAKE_SERVICE_API_KEY", "super-secret-value")
    env = runner.build_child_env("/tmp/ptc-stub", "rpc-token")
    assert "FAKE_SERVICE_API_KEY" not in env
    assert "super-secret-value" not in set(env.values())
    assert env["PYTHONPATH"] == "/tmp/ptc-stub"


def test_success_exit_code_is_zero() -> None:
    result = _run("print('done')\n", _config())
    assert result["status"] == "ok"
    assert result["exit_code"] == 0
    assert result["error"] == ""


def test_no_tool_import_needed_for_pure_compute() -> None:
    result = _run("print(sum(range(10)))\n", _config(), {})
    assert result["status"] == "ok"
    assert result["output"].strip() == "45"


def test_orphan_free_temp_dirs_cleaned() -> None:
    # Scripts are written under the sandbox-writable TEMP_DIR, not OS /tmp
    # (bwrap masks /tmp with a tmpfs, which hid the script from the child).
    root = runner._PTC_TMP_ROOT
    before = set(root.glob(runner.PTC_TMP_PREFIX + "*"))
    _run("print('x')\n", _config())
    after = set(root.glob(runner.PTC_TMP_PREFIX + "*"))
    assert after <= before
