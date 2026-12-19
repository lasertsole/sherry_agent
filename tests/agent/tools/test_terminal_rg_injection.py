"""Terminal exposes project `rg` and blocks standalone `grep` when rg is available.

Two layers: (1) a per-session `rg` shim is prepended to PATH so the agent can
use ripgrep without installing it; (2) `grep`/`egrep`/`fgrep` as standalone
commands are refused with guidance so the agent switches to rg. Both are
scoped to sessions with an explicit project binding and fail open otherwise.
"""

from __future__ import annotations

import os

import pytest
from langchain_core.tools import ToolException

import agent.tools.pub_base.rg_resolver as rg_resolver_module
import agent.tools.terminal.core as terminal
import config.path as path_module
import runtime.session.project_dir as project_dir_module

pytestmark = [
    pytest.mark.filterwarnings("ignore:The shell tool has no safeguards"),
    pytest.mark.unit,
]

_SID = "sess-rg-injection"


@pytest.fixture
def sessions_root(tmp_path, monkeypatch):
    root = tmp_path / "sessions"
    root.mkdir()
    monkeypatch.setattr(path_module, "SESSIONS_DIR", root)
    return root


@pytest.fixture
def project_bound(monkeypatch):
    monkeypatch.setattr(project_dir_module, "project_dir_source", lambda sid: "session")


@pytest.fixture
def unbound(monkeypatch):
    monkeypatch.setattr(project_dir_module, "project_dir_source", lambda sid: "default")


@pytest.fixture
def rg_available(monkeypatch, tmp_path):
    rg = tmp_path / "rg"
    rg.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(rg_resolver_module, "resolve_rg", lambda: str(rg))


@pytest.fixture
def rg_unavailable(monkeypatch):
    monkeypatch.setattr(rg_resolver_module, "resolve_rg", lambda: None)


def _scrub(monkeypatch):
    monkeypatch.setattr(terminal, "scrub_env", lambda base_env=None: {"PATH": "/bin"})


# ---------------------------------------------------------------------------
# PATH injection
# ---------------------------------------------------------------------------
def test_rg_injected_when_project_dir(monkeypatch, sessions_root, project_bound, rg_available):
    _scrub(monkeypatch)

    env = terminal._child_env(_SID)

    bin_dir = sessions_root / _SID / "bin"
    assert env["PATH"].startswith(str(bin_dir) + os.pathsep)
    assert (bin_dir / "rg").is_file()


def test_rg_not_injected_without_project_dir(monkeypatch, unbound, rg_available):
    _scrub(monkeypatch)

    assert terminal._child_env(_SID)["PATH"] == "/bin"


# ---------------------------------------------------------------------------
# grep blocking
# ---------------------------------------------------------------------------
def test_grep_blocked_when_rg_available(project_bound, rg_available):
    with pytest.raises(ToolException, match="rg"):
        terminal.SafeShellTool._check_grep_blocked("grep -rn 'foo' .", _SID)


def test_grep_allowed_when_rg_unavailable(project_bound, rg_unavailable):
    terminal.SafeShellTool._check_grep_blocked("grep -rn 'foo' .", _SID)


def test_grep_allowed_without_project_dir(unbound, rg_available):
    terminal.SafeShellTool._check_grep_blocked("grep -rn 'foo' .", _SID)


def test_rg_not_blocked(project_bound, rg_available):
    terminal.SafeShellTool._check_grep_blocked("rg 'foo' .", _SID)


def test_git_grep_not_blocked(project_bound, rg_available):
    terminal.SafeShellTool._check_grep_blocked("git grep 'foo'", _SID)


def test_piped_grep_blocked(project_bound, rg_available):
    with pytest.raises(ToolException, match="rg"):
        terminal.SafeShellTool._check_grep_blocked("cat file | grep pattern", _SID)


def test_fail_open_on_error(monkeypatch, project_bound):
    def _boom():
        raise RuntimeError("resolver exploded")

    monkeypatch.setattr(rg_resolver_module, "resolve_rg", _boom)
    terminal.SafeShellTool._check_grep_blocked("grep -rn 'foo' .", _SID)


def test_grep_in_truncated_long_command_is_still_blocked(project_bound, rg_available):
    long_command = " && ".join(["echo x"] * 40) + " && grep -rn 'foo' ."
    with pytest.raises(ToolException, match="rg"):
        terminal.SafeShellTool._check_grep_blocked(long_command, _SID)


def test_grep_after_newline_or_in_subshell_is_blocked(project_bound, rg_available):
    for command in (
        "cd /app\ngrep -rn 'foo' .",
        "echo $(grep -rn 'foo' .)",
        "find src -name '*.py' -exec grep -n foo {} +",
    ):
        with pytest.raises(ToolException, match="rg"):
            terminal.SafeShellTool._check_grep_blocked(command, _SID)
