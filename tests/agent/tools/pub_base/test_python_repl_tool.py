"""Tests for the sandboxed python_repl tool (sandbox-hardening Task 7).

Covers the sandbox-hardening spec:

- model-facing schema: ``PythonReplInput`` exposes ``query`` plus explicit
  per-call grants/timeout. The internal ``sandbox`` parameter stays on
  ``_run``/``_arun`` for server-side callers but is deliberately not
  model-visible (2026-11-09 audit H2).
- env scrub: Popen gains ``env=scrub_env()`` (no secret vars survive).
- cwd clamp: Popen gains ``cwd=str(ROOT_DIR)``.
- sandbox wrap: sandbox=True + backend present → ``backend.wrap([sys.executable,
  "-c", script], env)`` list exec form; backend None → direct list + env/cwd.
- scope guard: caller_scope != "main" + sandbox=False → ToolException;
  REQUIRED policy + sandbox=False → ToolException.
- async passthrough: ``_arun`` forwards sandbox the same way.
"""

from __future__ import annotations

from typing import Any, cast

import asyncio
import json
from pathlib import Path
import sys
import unittest.mock

import pytest
from config.path import ROOT_DIR
from langchain_core.tools import ToolException

import agent.tools.pub_base.sandbox_guard as sandbox_guard
import agent.tools.python_repl as python_repl
from agent.tools.python_repl import TimedPythonREPLTool, build_python_repl_tool


def _set_policy(monkeypatch, policy):
    """Set the policy at BOTH consumption points: the SandboxGuardMixin guard
    and python_repl's own _resolve_sandbox_argv read."""
    monkeypatch.setattr(sandbox_guard, "read_policy", lambda: policy)
    monkeypatch.setattr(python_repl, "read_policy", lambda: policy)


from agent.tools.pub_base.sandbox import SandboxPolicy


@pytest.fixture(autouse=True)
def _default_policy_auto(monkeypatch: pytest.MonkeyPatch):
    """Hermetic default policy for this file.

    The shipped (tracked) ``.env`` sets ``SANDBOX_POLICY=auto``; a deployment can
    set ``required``, which denies the main-agent ``sandbox=False`` bypass several
    tests here exercise. Tests that assert the REQUIRED behaviour call
    ``_set_policy`` themselves — that patch lands after this one and wins.
    """
    _set_policy(monkeypatch, SandboxPolicy.AUTO)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_OK_PAYLOAD = json.dumps({"out": "2\n", "err": "", "exc": None, "tb": None})


class _FakeProc:
    """Minimal Popen stand-in writing a valid _REPL_WRAPPER payload into stdout.

    The runner is fd-direct-write now: stdout/stderr are FILE handles (never
    pipes) and the flow waits with ``wait()`` — the fake therefore emits its
    envelope through ``kwargs["stdout"]`` at construction (before the parent
    closes its own handle) and serves ``wait()``.
    """

    _calls: list[dict[str, Any]]
    returncode: int

    def __init__(self, calls: list[dict[str, Any]], *args: object, **kwargs: object):
        self._calls = calls
        calls.append({"args": args, "kwargs": kwargs})
        self.returncode = 0
        handle = cast(Any, kwargs.get("stdout"))
        if hasattr(handle, "write"):
            handle.write(_OK_PAYLOAD.encode("utf-8"))

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode

    def communicate(self, timeout: float | None = None) -> tuple[str, str]:  # pragma: no cover
        raise AssertionError("the fd-direct-write path must not drain a pipe")

    def kill(self) -> None:
        pass


def _install_fake_popen(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Patch subprocess.Popen used by python_repl; return the call record list.

    Warms the sandbox probe cache with the REAL subprocess first: on hosts
    where bwrap is usable, get_backend() issues a probe Popen call (env =
    full os.environ) that would otherwise be recorded by the fake below and
    break the ``len(calls) == 1`` assertions. The probe result is cached for
    the process lifetime, so the warm-up makes every test environment-agnostic.
    """
    from agent.tools.pub_base.sandbox import SandboxPolicy, get_backend

    get_backend(SandboxPolicy.AUTO)

    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        python_repl.subprocess, "Popen", lambda *a, **kw: _FakeProc(calls, *a, **kw)
    )
    return calls


class _FakeBackend:
    """SandboxBackend-shaped fake recording wrap() inputs."""

    wrap_inputs: list[dict[str, Any]]

    def __init__(self) -> None:
        self.wrap_inputs = []

    def probe(self) -> bool:  # pragma: no cover - contract completeness only
        return True

    def wrap(
        self, cmd: list[str], env: dict[str, str], writable_roots: list | None = None
    ) -> tuple[list[str], dict[str, str]]:
        self.wrap_inputs.append({"cmd": cmd, "env": env})
        wrapped_env = dict(env)
        wrapped_env["SANDBOX_FAKE"] = "1"
        return (["fake-sandbox-runner", "--"] + cmd, wrapped_env)


# ---------------------------------------------------------------------------
# Schema auto-derivation (the OPPOSITE mechanism from terminal's explicit
# args_schema subclassing): PythonREPLTool defines no args_schema, so
# tool_call_schema is derived from the _run signature.
# ---------------------------------------------------------------------------


pytestmark = [pytest.mark.module]


#: The model-facing surface (H2: sandbox stays server-owned; ``timeout`` is
#: the per-call expiry aligned with the terminal tool).
_MODEL_FACING_REPL_FIELDS = {"query", "network_access", "extra_writable_roots", "timeout"}


def test_schema_is_query_only_and_hides_the_sandbox_switch():
    tool = build_python_repl_tool()
    props = tool.tool_call_schema.model_json_schema()["properties"]
    # H2 (2026-11-09 audit): the sandbox is server-owned policy, so the model
    # sees only the code argument plus its explicit per-call grants/timeout.
    assert set(props) == _MODEL_FACING_REPL_FIELDS


def test_class_level_tool_call_schema_access():
    # Plan acceptance one-liner (sandbox-hardening.md line 694) reads the
    # schema from the CLASS; the descriptor must support that too.
    props = TimedPythonREPLTool.tool_call_schema.model_json_schema()["properties"]
    assert set(props) == _MODEL_FACING_REPL_FIELDS


def test_schema_is_explicit_query_only_input():
    # The explicit args_schema is what keeps the internal sandbox parameter out.
    from agent.tools.python_repl import PythonReplInput

    assert TimedPythonREPLTool.model_fields["args_schema"].default is PythonReplInput
    assert set(PythonReplInput.model_fields) == _MODEL_FACING_REPL_FIELDS


# ---------------------------------------------------------------------------
# Env scrub + cwd clamp on the Popen spawn point
# ---------------------------------------------------------------------------


def test_popen_gets_scrubbed_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MAIN_LLM_API_KEY", "sk-secret")
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-secret")
    monkeypatch.setenv("SHERRY_BENIGN_VAR_XYZ", "keep-me")
    calls = _install_fake_popen(monkeypatch)

    tool = build_python_repl_tool()
    tool.run({"query": "print(1+1)"})

    assert len(calls) == 1
    env = calls[0]["kwargs"]["env"]
    assert env is not None
    assert "MAIN_LLM_API_KEY" not in env
    assert "TAVILY_API_KEY" not in env
    assert env["SHERRY_BENIGN_VAR_XYZ"] == "keep-me"
    assert "PATH" in env  # keep-by-name rule keeps the child functional


def test_popen_cwd_clamped_to_root_dir(monkeypatch: pytest.MonkeyPatch):
    calls = _install_fake_popen(monkeypatch)

    tool = build_python_repl_tool()
    tool.run({"query": "print(1+1)"})

    assert calls[0]["kwargs"]["cwd"] == str(ROOT_DIR)


# ---------------------------------------------------------------------------
# Sandbox wrap path (list exec form) vs backend-None direct path
# ---------------------------------------------------------------------------


def test_backend_wrap_path_uses_list_exec(monkeypatch: pytest.MonkeyPatch):
    calls = _install_fake_popen(monkeypatch)
    backend = _FakeBackend()
    monkeypatch.setattr(python_repl, "get_backend", lambda policy: backend)
    _set_policy(monkeypatch, SandboxPolicy.AUTO)

    tool = build_python_repl_tool()
    tool.run({"query": "print(1+1)"})

    # backend.wrap received the interpreter argv (list, not string).
    assert len(backend.wrap_inputs) == 1
    assert backend.wrap_inputs[0]["cmd"][0] == sys.executable
    assert backend.wrap_inputs[0]["cmd"][1] == "-c"

    # Popen first arg IS the wrapped LIST (never a string).
    assert len(calls) == 1
    argv = calls[0]["args"][0]
    assert isinstance(argv, list)
    assert argv == ["fake-sandbox-runner", "--", sys.executable, "-c", argv[4]]
    assert argv[4].startswith("import sys, json, traceback")  # _REPL_WRAPPER intact
    # wrap's env mutation flows into Popen.
    assert calls[0]["kwargs"]["env"]["SANDBOX_FAKE"] == "1"
    assert calls[0]["kwargs"]["cwd"] == str(ROOT_DIR)


def test_backend_none_keeps_direct_list_with_env_cwd(
    monkeypatch: pytest.MonkeyPatch,
):
    calls = _install_fake_popen(monkeypatch)
    monkeypatch.setattr(python_repl, "get_backend", lambda policy: None)
    _set_policy(monkeypatch, SandboxPolicy.AUTO)

    tool = build_python_repl_tool()
    tool.run({"query": "print(1+1)"})

    assert len(calls) == 1
    argv = calls[0]["args"][0]
    assert isinstance(argv, list)
    assert argv[0] == sys.executable
    assert argv[1] == "-c"
    assert argv[2].startswith("import sys, json, traceback")  # _REPL_WRAPPER intact
    assert calls[0]["kwargs"]["env"] is not None
    assert calls[0]["kwargs"]["cwd"] == str(ROOT_DIR)


def test_policy_off_never_touches_backend(monkeypatch: pytest.MonkeyPatch):
    calls = _install_fake_popen(monkeypatch)

    def _forbidden(policy):
        raise AssertionError("get_backend must not be called under policy=off")

    monkeypatch.setattr(python_repl, "get_backend", _forbidden)
    _set_policy(monkeypatch, SandboxPolicy.OFF)

    tool = build_python_repl_tool()
    tool.run({"query": "print(1+1)"})

    assert len(calls) == 1
    assert isinstance(calls[0]["args"][0], list)


def test_auto_degrade_emits_one_loguru_info_line(monkeypatch: pytest.MonkeyPatch):
    _install_fake_popen(monkeypatch)
    monkeypatch.setattr(python_repl, "get_backend", lambda policy: None)
    _set_policy(monkeypatch, SandboxPolicy.AUTO)

    records: list[str] = []
    sink_id = python_repl.logger.add(records.append, level="INFO")
    try:
        tool = build_python_repl_tool()
        tool.run({"query": "print(1+1)"})
    finally:
        python_repl.logger.remove(sink_id)

    degrade_lines = [r for r in records if "sandbox unavailable" in r]
    assert len(degrade_lines) == 1
    assert "unsandboxed" in degrade_lines[0]


# ---------------------------------------------------------------------------
# Scope / policy guards
# ---------------------------------------------------------------------------


def _subagent_tool() -> TimedPythonREPLTool:
    tool = build_python_repl_tool()
    tool.metadata = {"idempotent": False, "caller_scope": "subagent"}
    return tool


def test_scope_deny_subagent_sandbox_false():
    tool = _subagent_tool()
    with pytest.raises(ToolException) as excinfo:
        tool._run("print(1)", sandbox=False)
    msg = str(excinfo.value)
    assert "main-session" in msg or "main" in msg


def test_scope_deny_main_sandbox_false_allowed(monkeypatch: pytest.MonkeyPatch):
    calls = _install_fake_popen(monkeypatch)
    monkeypatch.setattr(python_repl, "get_backend", lambda policy: None)
    _set_policy(monkeypatch, SandboxPolicy.AUTO)

    tool = build_python_repl_tool()  # default metadata → caller_scope=main
    out = tool._run("print(1)", sandbox=False)
    assert out == "2\n"
    assert len(calls) == 1


def test_required_policy_deny_sandbox_false(monkeypatch: pytest.MonkeyPatch):
    _set_policy(monkeypatch, SandboxPolicy.REQUIRED)
    tool = build_python_repl_tool()  # main scope, but REQUIRED denies anyway
    with pytest.raises(ToolException) as excinfo:
        tool._run("print(1)", sandbox=False)
    msg = str(excinfo.value)
    assert "main-session" in msg or "main" in msg


def test_subagent_sandbox_true_without_a_backend_is_refused(
    monkeypatch: pytest.MonkeyPatch,
):
    """H3: a subagent has no HITL card, so the AUTO degrade must refuse."""
    calls = _install_fake_popen(monkeypatch)
    monkeypatch.setattr(python_repl, "get_backend", lambda policy: None)
    import agent.tools.pub_base.sandbox as sandbox_mod

    monkeypatch.setattr(sandbox_mod, "sandbox_effective", lambda requested=True: False)
    _set_policy(monkeypatch, SandboxPolicy.AUTO)
    tool = _subagent_tool()

    with pytest.raises(ToolException) as excinfo:
        tool._run("print(1)", sandbox=True)

    message = str(excinfo.value)
    assert "no operator approval path" in message
    assert "subagent" in message
    assert calls == [], "a refused degrade must not spawn"


def test_main_sandbox_true_without_a_backend_still_degrades(
    monkeypatch: pytest.MonkeyPatch,
):
    calls = _install_fake_popen(monkeypatch)
    monkeypatch.setattr(python_repl, "get_backend", lambda policy: None)
    import agent.tools.pub_base.sandbox as sandbox_mod

    monkeypatch.setattr(sandbox_mod, "sandbox_effective", lambda requested=True: False)
    _set_policy(monkeypatch, SandboxPolicy.AUTO)
    tool = build_python_repl_tool()

    out = tool._run("print(1)", sandbox=True)

    assert out == "2\n"
    assert len(calls) == 1


def test_scope_subagent_sandbox_true_unaffected(monkeypatch: pytest.MonkeyPatch):
    calls = _install_fake_popen(monkeypatch)
    monkeypatch.setattr(python_repl, "get_backend", lambda policy: None)
    _set_policy(monkeypatch, SandboxPolicy.AUTO)

    tool = _subagent_tool()
    out = tool._run("print(1)", sandbox=True)
    assert out == "2\n"
    assert len(calls) == 1


def _install_payload_popen(monkeypatch: pytest.MonkeyPatch, payload: bytes) -> None:
    """A Popen double that writes *payload* into the fd-direct stdout handle."""

    class _Proc:
        returncode = 0

        def __init__(self, *args: object, **kwargs: object):
            handle = cast(Any, kwargs.get("stdout"))
            if hasattr(handle, "write"):
                handle.write(payload)

        def wait(self, timeout: float | None = None) -> int:
            return 0

        def kill(self) -> None:
            pass

    monkeypatch.setattr(python_repl.subprocess, "Popen", lambda *a, **kw: _Proc(*a, **kw))


def test_a_malformed_envelope_is_a_clean_tool_error(monkeypatch: pytest.MonkeyPatch):
    """M19: valid JSON without ``exc`` must not raise KeyError out of the tool."""
    _install_payload_popen(monkeypatch, b'{"out": "partial"}')

    result = build_python_repl_tool()._run("print(1)")

    assert cast(str, result).startswith("Error: malformed REPL output")


def test_an_undecodable_stdout_is_a_clean_tool_error(monkeypatch: pytest.MonkeyPatch):
    _install_payload_popen(monkeypatch, b"not json at all")

    result = build_python_repl_tool()._run("print(1)")

    assert cast(str, result).startswith("Error: failed to parse output")


def test_a_missing_out_key_reads_as_empty_output(monkeypatch: pytest.MonkeyPatch):
    _install_payload_popen(monkeypatch, b'{"exc": null}')

    assert build_python_repl_tool()._run("print(1)") == "(no output)"


def test_public_run_discards_model_supplied_sandbox_false(monkeypatch: pytest.MonkeyPatch):
    # H2 (2026-11-09 audit): the model cannot reach the internal switch. A
    # forged ``sandbox=false`` is dropped by the query-only args_schema, so the
    # run stays on the sandboxed/default path.
    calls = _install_fake_popen(monkeypatch)
    monkeypatch.setattr(python_repl, "get_backend", lambda policy: None)
    _set_policy(monkeypatch, SandboxPolicy.AUTO)

    tool = build_python_repl_tool()
    out = tool.run({"query": "print(1)", "sandbox": False})

    assert out == "2\n"
    assert len(calls) == 1


def test_scope_deny_still_applies_to_internal_callers(monkeypatch: pytest.MonkeyPatch):
    # The server-side parameter keeps its guard (tool layer, not HITL).
    _install_fake_popen(monkeypatch)
    _set_policy(monkeypatch, SandboxPolicy.REQUIRED)
    tool = build_python_repl_tool()
    with pytest.raises(ToolException):
        tool._run("print(1)", sandbox=False)


# ---------------------------------------------------------------------------
# Async passthrough
# ---------------------------------------------------------------------------


def test_arun_supports_sandbox_passthrough(monkeypatch: pytest.MonkeyPatch):
    calls = _install_fake_popen(monkeypatch)
    monkeypatch.setattr(python_repl, "get_backend", lambda policy: None)
    _set_policy(monkeypatch, SandboxPolicy.AUTO)

    tool = build_python_repl_tool()
    out = asyncio.run(tool._arun("print(1)", sandbox=True))
    assert out == "2\n"
    assert len(calls) == 1


def test_arun_scope_guard_applies(monkeypatch: pytest.MonkeyPatch):
    _install_fake_popen(monkeypatch)
    monkeypatch.setattr(python_repl, "get_backend", lambda policy: None)
    _set_policy(monkeypatch, SandboxPolicy.AUTO)

    tool = _subagent_tool()
    with pytest.raises(ToolException):
        asyncio.run(tool._arun("print(1)", sandbox=False))


# ---------------------------------------------------------------------------
# Real-exec happy path: proves the _REPL_WRAPPER stdin-feed protocol (well,
# -c argv feed) survives the rework. Spawns one real python subprocess.
# ---------------------------------------------------------------------------


def test_real_exec_wrapper_protocol_intact():
    tool = build_python_repl_tool()
    out = tool.run({"query": "print(1+1)"})
    assert "2" in out


def test_run_with_timeout_absorbs_unexpected_kwargs():
    # The plan's **kwargs placeholder absorbs extras silently — pin that
    # contract so future callers know it does not raise.
    calls = []
    proc = _FakeProc(calls, [sys.executable, "-c", "pass"])
    with unittest.mock.patch.object(python_repl.subprocess, "Popen", return_value=proc):
        out = python_repl._run_with_timeout("pass", 5, True, future_flag="x")
    assert isinstance(out, tuple) and isinstance(out[0], str)


# ---------------------------------------------------------------------------
# Sensitive-file assessment: no deny-read regex is added for python_repl because the
# restricted builtins already exclude `open` / `__import__` — lock that barrier
# so a future builtins-dict broadening cannot silently open the read path.
# ---------------------------------------------------------------------------


def test_open_is_unavailable_in_restricted_builtins():
    out, _sandboxed = python_repl._run_with_timeout('open("/etc/passwd")', 10, sandbox=False)
    assert "NameError" in out
    assert "open" in out


def test_import_is_unavailable_in_restricted_builtins():
    out, _sandboxed = python_repl._run_with_timeout('__import__("os").getcwd()', 10, sandbox=False)
    assert "NameError" in out
    assert "__import__" in out


def test_benign_repl_code_still_executes():
    out, _sandboxed = python_repl._run_with_timeout("print(sum(range(5)))", 10, sandbox=False)
    assert out.strip() == "10"


# 2026-11-09 audit H4: the builtins set alone cannot stop class introspection.
def test_class_introspection_escape_refused_before_spawn(monkeypatch: pytest.MonkeyPatch):
    calls = _install_fake_popen(monkeypatch)

    out, ran_sandboxed = python_repl._run_with_timeout(
        "print(().__class__.__base__.__subclasses__())", 10, sandbox=False
    )

    assert "refused" in out
    assert "not allowed in restricted code" in out
    assert "attribute access" in out
    assert ran_sandboxed is False
    assert calls == [], "a refused script must never spawn a child"


def test_introspection_helpers_removed_from_builtins():
    snippets = {
        "getattr": "getattr(1, 'real')",
        "type": "type(1)",
        "dir": "dir()",
        "vars": "vars()",
    }
    for helper, snippet in snippets.items():
        out, _sandboxed = python_repl._run_with_timeout(snippet, 10, sandbox=False)
        assert "NameError" in out, f"{helper} must be absent, got: {out}"
        assert helper in out


# ---------------------------------------------------------------------------
# Child-process safety: import refusal and the bounded timeout reap
# ---------------------------------------------------------------------------


class TestChildProcessSafety:
    @pytest.mark.timeout(30)
    def test_an_import_is_refused_before_any_spawn(self, monkeypatch: pytest.MonkeyPatch):
        """Imports cannot work under the restricted builtins.

        The child used to fail with ``ImportError('__import__ not found')``,
        which reads as a broken tool; the call must now be refused up front with
        a message naming the tools that can do the job, without spawning.
        """
        calls = _install_fake_popen(monkeypatch)

        from agent.tools.python_repl import build_python_repl_tool

        tool = build_python_repl_tool()
        result = tool._run(
            "import os; os.system('sleep 3 & echo quick')",
            sandbox=False,
            session_id="s-repl-import",
        )

        assert "cannot import modules" in result
        assert "terminal" in result
        assert calls == [], "the refusal must happen before spawning a child"

    def test_the_timeout_path_reaps_instead_of_draining(self, monkeypatch):
        """A timeout must use the bounded reap, never an unbounded communicate()."""
        import subprocess as sp

        import agent.tools.python_repl as repl_mod
        from agent.tools.terminal import bg_registry as bg_registry_mod

        calls: list[str] = []

        class _HangingProc:
            returncode = -9
            pid = 424242

            def __init__(self, *args, **kwargs):
                pass

            def wait(self, timeout=None):
                calls.append("wait")
                raise sp.TimeoutExpired("cmd", timeout or 0)

            def communicate(self, timeout=None):  # pragma: no cover
                calls.append("communicate")
                raise AssertionError("the timeout path must not drain a pipe")

            def kill(self):
                calls.append("kill")

            def terminate(self):
                calls.append("terminate")

            def poll(self):
                return None

        monkeypatch.setattr(repl_mod.subprocess, "Popen", lambda *a, **kw: _HangingProc())
        monkeypatch.setattr(
            repl_mod, "kill_process_tree", lambda proc, **kw: calls.append("kill_tree")
        )
        # Refuse adoption so the kill fallback (the bounded reap) is exercised.
        monkeypatch.setattr(bg_registry_mod, "open_background_output", lambda *a, **kw: None)

        result, _ = repl_mod._run_with_timeout("1", timeout=1, sandbox=False)

        assert "timed out" in result
        assert "kill_tree" in calls and "communicate" not in calls


# ---------------------------------------------------------------------------
# The expiry bound: one wall clock for terminal and python_repl
# ---------------------------------------------------------------------------


def test_the_tool_passes_the_shared_terminal_wall_clock(monkeypatch: pytest.MonkeyPatch):
    """``_run`` must hand the terminal's default to the child, not a literal.

    With no per-call ``timeout`` argument this constant IS the expiry: a
    regression to a private (shorter) literal is what killed one light-weight
    calculation in the 2026-12-06 Anon demo run.
    """
    import agent.tools.terminal as terminal_mod
    from config.features.agent_side import TOOLS_TIMEOUTS

    captured: dict[str, object] = {}

    def _fake_run_with_timeout(query, timeout, *args, **kwargs):
        captured["timeout"] = timeout
        return "(no output)", True

    monkeypatch.setattr(python_repl, "_run_with_timeout", _fake_run_with_timeout)
    monkeypatch.setattr(python_repl, "ensure_checkpoint", lambda *a, **kw: None)
    monkeypatch.setattr(python_repl, "record_verification_evidence", lambda *a, **kw: None)
    monkeypatch.setattr(terminal_mod, "_record_shell_writes", lambda *a, **kw: None)

    tool = build_python_repl_tool()
    tool._run("print(1)", sandbox=True, session_id="s-repl-bound")

    assert captured["timeout"] == python_repl.PYTHON_REPL_TIMEOUT
    assert captured["timeout"] == TOOLS_TIMEOUTS["terminal_timeout_seconds"]
    assert captured["timeout"] == TOOLS_TIMEOUTS["python_repl_timeout_seconds"]


# ---------------------------------------------------------------------------
# emit_image: the REPL can attach an image the model reads natively
# ---------------------------------------------------------------------------

#: A real 2x2 PNG (decode-able, so the media pipeline keeps the block).
_TINY_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000002000000020802000000fdd49a73"
    "0000001649444154789c63fccfc0c0c0c0c0c4c0c0c0c0c000000d1d01036ac29be"
    "90000000049454e44ae426082"
)


def _emitted_result(command: str, session_id: str = "") -> Any:
    """Run the child, then the result formatter — the image path end to end."""
    images: list[str] = []
    text, _ = python_repl._run_with_timeout(command, timeout=20, sandbox=False, images_out=images)
    return python_repl._image_result(text, images, session_id)


class TestEmitImage:
    def test_envelope_carries_the_emitted_paths(self, tmp_path):
        image = tmp_path / "chart.png"
        image.write_bytes(_TINY_PNG)
        images: list[str] = []

        text, _ = python_repl._run_with_timeout(
            f"emit_image({str(image)!r})\nprint('done')",
            timeout=20,
            sandbox=False,
            images_out=images,
        )

        assert text == "done\n"
        assert images == [str(image)]

    def test_native_vision_attaches_text_plus_image_block(self, tmp_path, monkeypatch):
        from agent.middlewares.media_pipeline import tool_media

        monkeypatch.setitem(tool_media.MEDIA_PIPELINE, "main_llm_native_multimodal", "true")
        image = tmp_path / "chart.png"
        image.write_bytes(_TINY_PNG)

        content = _emitted_result(f"emit_image({str(image)!r})\nprint('chart ready')")

        assert isinstance(content, list)
        assert content[0]["type"] == "text"
        assert "chart ready" in content[0]["text"]
        assert str(image) in content[0]["text"]
        assert content[1]["type"] == "image_url"
        assert content[1]["image_url"]["url"].startswith("data:image/")

    def test_non_vision_model_keeps_text_only(self, tmp_path, monkeypatch):
        from agent.middlewares.media_pipeline import tool_media

        monkeypatch.setitem(tool_media.MEDIA_PIPELINE, "main_llm_native_multimodal", "false")
        image = tmp_path / "chart.png"
        image.write_bytes(_TINY_PNG)

        content = _emitted_result(f"emit_image({str(image)!r})\nprint('chart ready')")

        assert isinstance(content, str)
        assert "chart ready" in content
        assert str(image) in content

    def test_missing_file_fails_open_to_text(self, tmp_path, monkeypatch):
        from agent.middlewares.media_pipeline import tool_media

        monkeypatch.setitem(tool_media.MEDIA_PIPELINE, "main_llm_native_multimodal", "true")
        missing = tmp_path / "nope.png"

        content = _emitted_result(f"emit_image({str(missing)!r})\nprint('still fine')")

        assert isinstance(content, str)
        assert "still fine" in content

    def test_error_path_drops_the_images(self, tmp_path):
        image = tmp_path / "chart.png"
        image.write_bytes(_TINY_PNG)
        images: list[str] = []

        text, _ = python_repl._run_with_timeout(
            f"emit_image({str(image)!r})\nraise ValueError('boom')",
            timeout=20,
            sandbox=False,
            images_out=images,
        )

        assert text.startswith("Error: ValueError")
        assert images == []

    def test_the_tool_wires_images_into_its_result(self, tmp_path, monkeypatch):
        """The tool (not just the runner) must pass images through to the result."""
        from agent.middlewares.media_pipeline import tool_media

        monkeypatch.setitem(tool_media.MEDIA_PIPELINE, "main_llm_native_multimodal", "true")
        image = tmp_path / "chart.png"
        image.write_bytes(_TINY_PNG)
        monkeypatch.setattr(python_repl, "ensure_checkpoint", lambda *a, **k: None)
        monkeypatch.setattr(python_repl, "record_verification_evidence", lambda *a, **k: None)
        monkeypatch.setattr(python_repl, "_resolve_session_cwd", lambda *a, **k: str(tmp_path))
        import agent.tools.terminal as terminal

        monkeypatch.setattr(terminal, "_record_shell_writes", lambda *a, **k: None)

        tool = TimedPythonREPLTool()
        content = asyncio.run(
            tool._arun(
                f"emit_image({str(image)!r})\nprint('wired')",
                sandbox=False,
                session_id="png-session",
            )
        )

        assert isinstance(content, list)
        assert content[0]["text"].startswith("wired")
        assert content[1]["type"] == "image_url"


def test_wrap_receives_protected_subpaths_and_network_policy(monkeypatch, tmp_path):
    from agent.tools.pub_base.sandbox import NetworkPolicy

    project = tmp_path / "proj"
    (project / ".git" / "hooks").mkdir(parents=True)
    (project / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (project / ".sherry").mkdir()
    calls = _install_fake_popen(monkeypatch)

    class _RichBackend(_FakeBackend):
        def __init__(self) -> None:
            super().__init__()
            self.last: dict[str, Any] = {}

        def wrap(
            self,
            cmd,
            env,
            writable_roots=None,
            *,
            allow_network=False,
            read_only_subpaths=(),
            network_policy=None,
        ):
            self.last = {
                "read_only_subpaths": tuple(read_only_subpaths),
                "network_policy": network_policy,
            }
            return super().wrap(cmd, env, writable_roots)

    backend = _RichBackend()
    monkeypatch.setattr(python_repl, "get_backend", lambda policy: backend)
    _set_policy(monkeypatch, SandboxPolicy.AUTO)
    monkeypatch.setenv("SANDBOX_NETWORK", "deny")

    result, ran_sandboxed = python_repl._run_with_timeout(
        "print(1)", 5, sandbox=True, writable_roots=[project]
    )

    assert ran_sandboxed is True
    assert result == "2\n"
    assert len(calls) == 1
    assert backend.last["network_policy"] is NetworkPolicy.DENY
    assert set(backend.last["read_only_subpaths"]) == {
        (project / ".git" / "hooks").resolve(),
        (project / ".git" / "config").resolve(),
        (project / ".sherry").resolve(),
    }


def test_python_repl_grants_pass_network_policy_and_extra_roots(monkeypatch, tmp_path):
    from agent.tools.pub_base.sandbox import (
        NetworkPolicy,
        args_approval_digest,
        record_sandbox_approval,
    )

    project = tmp_path / "proj"
    (project / ".git" / "hooks").mkdir(parents=True)
    extra = tmp_path / "extra"
    extra.mkdir()
    calls = _install_fake_popen(monkeypatch)

    class _GrantBackend(_FakeBackend):
        def __init__(self) -> None:
            super().__init__()
            self.last: dict[str, Any] = {}

        def wrap(
            self,
            cmd,
            env,
            writable_roots=None,
            *,
            allow_network=False,
            read_only_subpaths=(),
            network_policy=None,
        ):
            self.last = {
                "writable_roots": tuple(writable_roots or ()),
                "network_policy": network_policy,
                "read_only_subpaths": tuple(read_only_subpaths),
            }
            return super().wrap(cmd, env, writable_roots)

    backend = _GrantBackend()
    monkeypatch.setattr(python_repl, "get_backend", lambda policy: backend)
    _set_policy(monkeypatch, SandboxPolicy.AUTO)
    monkeypatch.setattr(python_repl, "_resolve_session_cwd", lambda *a, **k: str(project))
    monkeypatch.setattr(python_repl, "ensure_checkpoint", lambda *a, **k: None)
    monkeypatch.setattr(python_repl, "record_verification_evidence", lambda *a, **k: None)
    import agent.tools.terminal as terminal

    monkeypatch.setattr(terminal, "_record_shell_writes", lambda *a, **k: None)
    monkeypatch.setenv("SANDBOX_NETWORK", "ask")
    session = "s-py-grants"
    args = {"query": "print(1)", "extra_writable_roots": [str(extra)]}
    from agent.tools.pub_base.sandbox import tool_command_text

    cmd_text = tool_command_text("python_repl", args)
    digest = args_approval_digest("python_repl", cmd_text, extra_writable_roots=[str(extra)])
    record_sandbox_approval(session, "network", digest)
    record_sandbox_approval(session, "extra_roots", digest)

    tool = build_python_repl_tool()
    tool._run(
        "print(1)",
        sandbox=True,
        session_id=session,
        network_access=True,
        extra_writable_roots=[str(extra)],
    )

    assert len(calls) == 1
    assert backend.last["network_policy"] is NetworkPolicy.ALLOW
    assert extra.resolve() in backend.last["writable_roots"]
    assert (project / ".git" / "hooks").resolve() in backend.last["read_only_subpaths"]


# ---------------------------------------------------------------------------
# Per-call timeout clamp + adopt-or-kill (aligned with terminal)
# ---------------------------------------------------------------------------


def test_clamp_timeout_enforces_the_shared_floor_and_ceiling():
    from config.features import TOOLS_TIMEOUTS

    default = TOOLS_TIMEOUTS["python_repl_timeout_seconds"]
    ceiling = TOOLS_TIMEOUTS["terminal_max_timeout_seconds"]
    assert python_repl._clamp_timeout(None) == default
    assert python_repl._clamp_timeout(0) == default
    assert python_repl._clamp_timeout(-5) == default
    assert python_repl._clamp_timeout(1) == default, "a model must not shorten the default"
    assert python_repl._clamp_timeout(default + 30) == default + 30
    assert python_repl._clamp_timeout(ceiling + 100) == ceiling


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("", False),
        ("   ", False),
        ("import time; time.sleep(9999)", False),
        ("time.sleep(9999)", False),
        ("sleep 9999", False),
        ("sum(range(10**9))", True),
        ("print('hi')", True),
    ],
)
def test_should_auto_background_python_excludes_bare_sleep(code, expected):
    assert python_repl._should_auto_background_python(code) is expected


def test_run_and_arun_forward_the_clamped_per_call_timeout(monkeypatch: pytest.MonkeyPatch):
    import asyncio

    from config.features import TOOLS_TIMEOUTS

    captured: list[int] = []

    def _fake_run_with_timeout(query, timeout, *args, **kwargs):
        captured.append(timeout)
        return "(no output)", True

    monkeypatch.setattr(python_repl, "_run_with_timeout", _fake_run_with_timeout)
    monkeypatch.setattr(python_repl, "ensure_checkpoint", lambda *a, **kw: None)
    monkeypatch.setattr(python_repl, "record_verification_evidence", lambda *a, **kw: None)
    import agent.tools.terminal as terminal_mod

    monkeypatch.setattr(terminal_mod, "_record_shell_writes", lambda *a, **kw: None)

    tool = build_python_repl_tool()
    tool._run("print(1)", timeout=9999)
    asyncio.run(tool._arun("print(1)", timeout=1))

    ceiling = TOOLS_TIMEOUTS["terminal_max_timeout_seconds"]
    default = TOOLS_TIMEOUTS["python_repl_timeout_seconds"]
    assert captured == [ceiling, default]


def test_timeout_adopts_to_shared_bg_registry_and_reinjects_on_compaction(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """A timed-out non-sleep script is adopted, not killed, and visible to terminal_bg."""
    import subprocess as sp

    from agent.tools.terminal import bg_registry as bg_mod

    calls: list[str] = []

    class _HangingProc:
        returncode = None
        pid = 777777

        def __init__(self, *args, **kwargs):
            pass

        def wait(self, timeout=None):
            calls.append("wait")
            raise sp.TimeoutExpired("cmd", timeout or 0)

        def communicate(self, timeout=None):
            calls.append("communicate")
            raise AssertionError("the timeout path must not drain a pipe")

        def kill(self):
            calls.append("kill")

        def terminate(self):
            calls.append("terminate")

        def poll(self):
            return None

    stdout_file = tmp_path / "adopted-stdout.log"
    stdout_file.write_text("partial output before timeout", encoding="utf-8")
    stderr_file = tmp_path / "adopted-stderr.log"
    retained = tmp_path / "evicted" / "terminal-bg-pybg.log"
    tmp_files = iter([stdout_file, stderr_file])

    def _open_tmp(*a, **kw):
        path = next(tmp_files)
        return path, open(path, "ab")

    monkeypatch.setattr(bg_mod, "open_background_output", lambda *a, **kw: retained)
    monkeypatch.setattr(
        bg_mod.background_registry, "start_popen_watcher", lambda *a, **kw: calls.append("watcher")
    )
    monkeypatch.setattr(python_repl.subprocess, "Popen", lambda *a, **kw: _HangingProc())
    monkeypatch.setattr(
        python_repl, "kill_process_tree", lambda proc, **kw: calls.append("kill_tree")
    )
    monkeypatch.setattr(python_repl, "open_stdout_tmp", _open_tmp)

    result, _ = python_repl._run_with_timeout(
        "sum(range(10**12))", timeout=120, sandbox=False, session_id="s-repl-adopt"
    )

    assert "automatically moved to the background" in result
    assert "action='output'" in result
    assert "pybg-" in result
    assert "kill_tree" not in calls and "communicate" not in calls
    assert "watcher" in calls
    assert stdout_file.exists(), "the adopted task owns the output file"
    assert "partial output before timeout" in result

    tasks = bg_mod.background_registry.list_session("s-repl-adopt")
    assert len(tasks) == 1
    task = tasks[0]
    try:
        assert task.task_id.startswith("pybg-")
        assert task.command.startswith("python_repl: ")
        assert task.pid == 777777
        assert task.status == "running" and task.live is True
        assert task.output_path == stdout_file
        assert task.retained_path == retained

        # Compression reminder reads the same registry (no extra wiring needed).
        from agent.middlewares.reminder_catalog.sources import _background_tasks_builder

        reminder = _background_tasks_builder("s-repl-adopt", {})
        assert reminder is not None and task.task_id in reminder
    finally:
        bg_mod.background_registry._tasks.pop(task.task_id, None)


def test_popen_watcher_settles_retains_and_notifies(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """``start_popen_watcher`` bridges sync Popen into the terminal watcher path."""
    import asyncio
    import time as _time

    from agent.tools.terminal import bg_registry as bg_mod

    src = tmp_path / "live-output.log"
    src.write_text("final output", encoding="utf-8")
    dest = tmp_path / "evicted" / "retained.log"
    dest.parent.mkdir(parents=True, exist_ok=True)

    async def _noop_notify(_task):
        return None

    async def _noop_auto_turn(_task):
        return None

    monkeypatch.setattr(bg_mod.background_registry, "_push_exit_notification", _noop_notify)
    monkeypatch.setattr(bg_mod.background_registry, "_trigger_auto_turn", _noop_auto_turn)
    monkeypatch.setattr(bg_mod, "TERMINAL_BG", {**bg_mod.TERMINAL_BG, "notify_on_exit": False})

    class _ExitingPopen:
        def wait(self):
            return 0

    async def _exercise():
        task_id = "pybg-watcher-test"
        task = bg_mod.BackgroundTask(
            task_id=task_id,
            session_id="s-repl-watch",
            pid=12345,
            command="python_repl: sum(range(10))",
            output_path=src,
            started_at=_time.monotonic(),
            pgid=12345,
            retained_path=dest,
        )
        task.live = True
        bg_mod.background_registry.register(task)
        try:
            bg_mod.background_registry.start_popen_watcher(
                task_id, _ExitingPopen(), "s-repl-watch", loop=asyncio.get_running_loop()
            )
            for _ in range(50):
                if task.status != "running":
                    break
                await asyncio.sleep(0.02)
            assert task.status == "completed"
            assert task.exit_code == 0
            assert task.live is False
            assert dest.exists() and dest.read_text(encoding="utf-8") == "final output"
            assert not src.exists()
        finally:
            bg_mod.background_registry._tasks.pop(task_id, None)

    asyncio.run(_exercise())
