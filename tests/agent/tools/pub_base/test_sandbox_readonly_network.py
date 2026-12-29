"""Read-only subpaths + SANDBOX_NETWORK policy (backends and tool wiring)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from loguru import logger

import agent.tools.pub_base.sandbox_bwrap as bwrap_mod
import agent.tools.pub_base.sandbox_landlock as landlock_mod
import agent.tools.pub_base.sandbox_seatbelt as seatbelt_mod
import agent.tools.pub_base.sandbox_win as win_mod
import agent.tools.terminal.core as terminal_core
from agent.tools.pub_base.sandbox import (
    DEFAULT_PROTECTED_SUBPATHS,
    NetworkPolicy,
    SandboxPolicy,
    parse_network_policy,
    protected_subpaths_for,
    read_network_policy,
)
from agent.tools.terminal import SafeShellTool

pytestmark = [pytest.mark.module]


# --------------------------------------------------------------------------
# Policy parsing
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("inherit", NetworkPolicy.INHERIT),
        ("deny", NetworkPolicy.DENY),
        ("allow", NetworkPolicy.ALLOW),
        ("ask", NetworkPolicy.ASK),
        ("  DENY ", NetworkPolicy.DENY),
        ("Allow", NetworkPolicy.ALLOW),
        (None, NetworkPolicy.INHERIT),
    ],
)
def test_parse_network_policy(raw, expected):
    assert parse_network_policy(raw) is expected


def test_parse_network_policy_unknown_raises():
    with pytest.raises(ValueError, match="SANDBOX_NETWORK"):
        parse_network_policy("bogus")


def test_read_network_policy_reads_env_each_call(monkeypatch):
    monkeypatch.delenv("SANDBOX_NETWORK", raising=False)
    assert read_network_policy() is NetworkPolicy.INHERIT
    monkeypatch.setenv("SANDBOX_NETWORK", "deny")
    assert read_network_policy() is NetworkPolicy.DENY
    monkeypatch.setenv("SANDBOX_NETWORK", "allow")
    assert read_network_policy() is NetworkPolicy.ALLOW


# --------------------------------------------------------------------------
# Protected subpaths
# --------------------------------------------------------------------------


def _make_project(tmp_path: Path) -> Path:
    project = tmp_path / "proj"
    (project / ".git" / "hooks").mkdir(parents=True)
    (project / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (project / ".sherry").mkdir()
    return project


def test_defaults_plus_env_additions_and_dedupe(tmp_path, monkeypatch):
    project = _make_project(tmp_path)
    extra = project / "secrets" / "lock"
    extra.parent.mkdir()
    extra.write_text("x", encoding="utf-8")
    monkeypatch.setenv(
        "SANDBOX_PROTECTED_SUBPATHS",
        f"secrets/lock{os.pathsep}.git/config{os.pathsep}",
    )

    paths = protected_subpaths_for(project)
    expected = [
        (project / ".git" / "hooks").resolve(),
        (project / ".git" / "config").resolve(),
        (project / ".sherry").resolve(),
        extra.resolve(),
    ]
    assert paths == expected
    assert len(DEFAULT_PROTECTED_SUBPATHS) == 3


def test_missing_defaults_are_skipped_unless_strict(tmp_path, monkeypatch):
    monkeypatch.delenv("SANDBOX_PROTECTED_SUBPATHS", raising=False)
    empty = tmp_path / "empty"
    empty.mkdir()
    assert protected_subpaths_for(empty) == []
    strict = protected_subpaths_for(empty, strict=True)
    assert [p.name for p in strict] == ["hooks", "config", ".sherry"]


@pytest.mark.parametrize("bad", ["../escape", "/etc/passwd", "a/../../b"])
def test_invalid_env_entries_raise(tmp_path, monkeypatch, bad):
    monkeypatch.setenv("SANDBOX_PROTECTED_SUBPATHS", bad)
    with pytest.raises(ValueError, match="SANDBOX_PROTECTED_SUBPATHS"):
        protected_subpaths_for(tmp_path)


def test_env_symlink_escape_raises(tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "proj"
    project.mkdir()
    (project / "link").symlink_to(outside, target_is_directory=True)
    monkeypatch.setenv("SANDBOX_PROTECTED_SUBPATHS", "link/file")
    with pytest.raises(ValueError, match="project root"):
        protected_subpaths_for(project, strict=True)


# --------------------------------------------------------------------------
# bwrap backend
# --------------------------------------------------------------------------


def test_bwrap_read_only_binds_after_writable_binds(tmp_path):
    project = _make_project(tmp_path)
    hook = (project / ".git" / "hooks").resolve()
    config = (project / ".git" / "config").resolve()
    missing = project / ".sherry" / "does-not-exist"
    cmd, _ = bwrap_mod.BwrapBackend().wrap(
        ["echo"], {}, [project], read_only_subpaths=[hook, config, missing]
    )
    hook_pos = cmd.index(str(hook))
    assert ["--ro-bind", str(hook), str(hook)] == cmd[hook_pos - 1 : hook_pos + 2]
    last_writable = max(i for i, tok in enumerate(cmd) if tok == "--bind")
    assert hook_pos > last_writable
    assert str(missing) not in cmd
    assert bwrap_mod.BwrapBackend.supports_read_only_subpaths is True


def test_bwrap_network_policy_overrides_legacy_flag():
    default, _ = bwrap_mod.BwrapBackend().wrap(["echo"], {}, [Path("/tmp")])
    assert "--share-net" not in default
    allowed, _ = bwrap_mod.BwrapBackend().wrap(
        ["echo"], {}, [Path("/tmp")], network_policy=NetworkPolicy.ALLOW
    )
    assert "--share-net" in allowed
    denied, _ = bwrap_mod.BwrapBackend().wrap(
        ["echo"],
        {},
        [Path("/tmp")],
        allow_network=True,
        network_policy=NetworkPolicy.DENY,
    )
    assert "--share-net" not in denied
    inherited, _ = bwrap_mod.BwrapBackend().wrap(
        ["echo"], {}, [Path("/tmp")], network_policy=NetworkPolicy.INHERIT
    )
    assert "--share-net" not in inherited
    legacy, _ = bwrap_mod.BwrapBackend().wrap(["echo"], {}, [Path("/tmp")], allow_network=True)
    assert "--share-net" in legacy


# --------------------------------------------------------------------------
# seatbelt backend
# --------------------------------------------------------------------------


def test_seatbelt_profile_denies_read_only_subpaths_after_write_allows(tmp_path):
    sub = tmp_path / "proj" / ".git" / "config"
    profile = seatbelt_mod.SeatbeltBackend().wrap(
        ["echo"], {}, [tmp_path / "proj"], read_only_subpaths=[sub]
    )[0][2]
    deny = f"(deny file-write* (subpath {json.dumps(str(sub))}))"
    assert deny in profile
    assert profile.index("(allow file-write* (subpath") < profile.index(deny)
    assert seatbelt_mod.SeatbeltBackend.supports_read_only_subpaths is True


def test_seatbelt_network_policy_only_deny_adds_rule():
    deny = seatbelt_mod.SeatbeltBackend().wrap(
        ["echo"], {}, [Path("/tmp")], network_policy=NetworkPolicy.DENY
    )[0][2]
    assert "(deny network*)" in deny
    for policy in (None, NetworkPolicy.INHERIT, NetworkPolicy.ALLOW):
        profile = seatbelt_mod.SeatbeltBackend().wrap(
            ["echo"], {}, [Path("/tmp")], allow_network=False, network_policy=policy
        )[0][2]
        if policy is None or policy is NetworkPolicy.INHERIT or policy is NetworkPolicy.ALLOW:
            assert "(deny network*)" not in profile


# --------------------------------------------------------------------------
# landlock / Windows capability degradation
# --------------------------------------------------------------------------


def test_landlock_warns_once_and_keeps_working(tmp_path, monkeypatch):
    monkeypatch.setattr(landlock_mod, "_WARNED_READ_ONLY_SUBPATHS", False)
    monkeypatch.setattr(landlock_mod, "_WARNED_NETWORK_DENY", False)
    monkeypatch.setattr(landlock_mod, "_probe_abi", lambda: 3)
    messages: list[str] = []
    sink = logger.add(lambda m: messages.append(str(m)), level="WARNING")
    try:
        backend = landlock_mod.LandlockBackend()
        assert backend.supports_read_only_subpaths is False
        backend.wrap(
            ["echo"],
            {},
            [tmp_path],
            read_only_subpaths=[tmp_path / ".git" / "hooks"],
            network_policy=NetworkPolicy.DENY,
        )
        backend.wrap(
            ["echo"],
            {},
            [tmp_path],
            read_only_subpaths=[tmp_path / ".git" / "hooks"],
            network_policy=NetworkPolicy.DENY,
        )
    finally:
        logger.remove(sink)
    warnings = [m for m in messages if "landlock:" in m]
    assert sum("read-only subpaths" in m for m in warnings) == 1
    assert sum("SANDBOX_NETWORK=deny" in m for m in warnings) == 1


def test_windows_warns_once_and_honors_network_policy(tmp_path, monkeypatch):
    monkeypatch.setattr(win_mod, "_WARNED_READ_ONLY_SUBPATHS", False)
    captured: dict[str, Any] = {}

    def fake_payload(cmd, roots, config, *, block_network=False):
        captured["block_network"] = block_network
        return {"cmd": cmd}

    monkeypatch.setattr(win_mod, "_launcher_payload", fake_payload)
    monkeypatch.setattr(win_mod, "build_launcher_source", lambda payload: "launcher")
    monkeypatch.setenv("SHERRY_WIN_SANDBOX_BLOCK_NETWORK", "0")
    messages: list[str] = []
    sink = logger.add(lambda m: messages.append(str(m)), level="WARNING")
    try:
        backend = win_mod.WinSandboxBackend()
        assert backend.supports_read_only_subpaths is False
        backend.wrap(
            ["echo"],
            {},
            [tmp_path],
            read_only_subpaths=[tmp_path / ".git" / "hooks"],
            network_policy=NetworkPolicy.ALLOW,
        )
        assert captured["block_network"] is False
        backend.wrap(
            ["echo"],
            {},
            [tmp_path],
            read_only_subpaths=[tmp_path / ".git" / "hooks"],
            network_policy=NetworkPolicy.DENY,
        )
        assert captured["block_network"] is True
        backend.wrap(["echo"], {}, [tmp_path])
        assert captured["block_network"] is False
    finally:
        logger.remove(sink)
    assert sum("read-only subpaths" in m for m in messages) == 1


# --------------------------------------------------------------------------
# Terminal / python_repl wiring
# --------------------------------------------------------------------------


class _RichBackend:
    supports_read_only_subpaths = True

    def __init__(self):
        self.calls: list[dict[str, Any]] = []

    def probe(self) -> bool:
        return True

    def sandbox_shell(self, cmd: str) -> list[str]:
        return ["/bin/sh", "-c", cmd]

    def wrap(
        self,
        cmd,
        env,
        writable_roots,
        *,
        allow_network=False,
        read_only_subpaths=(),
        network_policy=None,
    ):
        self.calls.append(
            {
                "read_only_subpaths": tuple(read_only_subpaths),
                "network_policy": network_policy,
                "allow_network": allow_network,
            }
        )
        return ["wrapped", *cmd], env


def test_terminal_passes_protected_subpaths_and_network_policy(tmp_path, monkeypatch):
    project = _make_project(tmp_path)
    backend = _RichBackend()
    monkeypatch.setattr(terminal_core, "get_backend", lambda policy: backend)
    monkeypatch.setattr(terminal_core, "read_policy", lambda: SandboxPolicy.AUTO)
    tool = SafeShellTool()

    monkeypatch.setenv("SANDBOX_NETWORK", "deny")
    argv, _ = tool._resolve_sandbox_argv("echo hi", {}, [project])
    assert argv and argv[0] == "wrapped"
    call = backend.calls[-1]
    assert call["network_policy"] is NetworkPolicy.DENY
    assert set(call["read_only_subpaths"]) == {
        (project / ".git" / "hooks").resolve(),
        (project / ".git" / "config").resolve(),
        (project / ".sherry").resolve(),
    }

    monkeypatch.delenv("SANDBOX_NETWORK", raising=False)
    tool._resolve_sandbox_argv("echo hi", {}, [project])
    assert backend.calls[-1]["network_policy"] is None


def test_terminal_invalid_policy_env_raises_tool_exception(tmp_path, monkeypatch):
    from langchain_core.tools import ToolException

    project = _make_project(tmp_path)
    monkeypatch.setattr(terminal_core, "get_backend", lambda policy: _RichBackend())
    monkeypatch.setattr(terminal_core, "read_policy", lambda: SandboxPolicy.AUTO)
    monkeypatch.setenv("SANDBOX_NETWORK", "bogus")
    with pytest.raises(ToolException, match="SANDBOX_NETWORK"):
        SafeShellTool()._resolve_sandbox_argv("echo hi", {}, [project])


def test_terminal_legacy_fake_backend_without_new_kwargs_still_works(tmp_path, monkeypatch):
    project = _make_project(tmp_path)

    class Legacy:
        def probe(self):
            return True

        def sandbox_shell(self, cmd):
            return ["/bin/sh", "-c", cmd]

        def wrap(self, cmd, env, writable_roots, *, allow_network=False):
            return ["legacy", *cmd], env

    monkeypatch.setattr(terminal_core, "get_backend", lambda policy: Legacy())
    monkeypatch.setattr(terminal_core, "read_policy", lambda: SandboxPolicy.AUTO)
    argv, _ = SafeShellTool()._resolve_sandbox_argv("echo hi", {}, [project])
    assert argv and argv[0] == "legacy"


def test_network_deny_hint_on_sandboxed_failure(monkeypatch):
    class _Proc:
        returncode = 22

        def __init__(self, *args, **kwargs):
            handle = kwargs.get("stdout")
            if hasattr(handle, "write"):
                handle.write(b"curl: (22) failed")
                handle.flush()

        def wait(self, timeout=None):
            return self.returncode

        def kill(self):
            return None

    from langchain_core.tools import ToolException

    monkeypatch.setattr(
        terminal_core.subprocess,
        "Popen",
        lambda *a, **kw: _Proc(*a, **kw),
    )
    monkeypatch.setenv("SANDBOX_NETWORK", "deny")
    tool = SafeShellTool()
    with pytest.raises(ToolException) as exc:
        tool._execute_sync(
            "curl https://example.com",
            shell=True,
            env={},
            encoding="utf-8",
            sandboxed=True,
        )
    assert "network disabled by SANDBOX_NETWORK=deny" in str(exc.value)

    monkeypatch.delenv("SANDBOX_NETWORK", raising=False)
    with pytest.raises(ToolException) as exc2:
        tool._execute_sync(
            "curl https://example.com",
            shell=True,
            env={},
            encoding="utf-8",
            sandboxed=True,
        )
    assert "network disabled by SANDBOX_NETWORK=deny" not in str(exc2.value)


def test_ptc_passes_read_only_subpaths_but_keeps_its_rpc_network(tmp_path, monkeypatch):
    import sys

    import agent.tools.ptc.runner as runner

    project = _make_project(tmp_path)
    backend = _RichBackend()
    monkeypatch.setattr(runner, "get_backend", lambda policy: backend)
    monkeypatch.setattr(runner, "read_policy", lambda: SandboxPolicy.AUTO)
    monkeypatch.setenv("SANDBOX_NETWORK", "deny")

    argv, _ = runner._resolve_sandboxed_argv(
        [sys.executable, "child.py"], {}, [project], allow_network=True
    )

    assert argv and argv[0] == "wrapped"
    call = backend.calls[-1]
    assert call["allow_network"] is True
    assert call["network_policy"] is None
    assert (project / ".git" / "hooks").resolve() in call["read_only_subpaths"]


def test_network_policy_ask_behaves_like_deny_at_backend_level(tmp_path):
    bwrap, _ = bwrap_mod.BwrapBackend().wrap(
        ["echo"], {}, [tmp_path], network_policy=NetworkPolicy.ASK
    )
    assert "--share-net" not in bwrap
    seat = seatbelt_mod.SeatbeltBackend().wrap(
        ["echo"], {}, [tmp_path], network_policy=NetworkPolicy.ASK
    )[0][2]
    assert "(deny network*)" in seat
    captured = {}
    import agent.tools.pub_base.sandbox_win as win_mod

    orig = win_mod._launcher_payload
    orig_build = win_mod.build_launcher_source
    try:
        win_mod._launcher_payload = lambda cmd, roots, config, *, block_network=False: (
            captured.setdefault("block", block_network) or {"cmd": cmd}
        )
        win_mod.build_launcher_source = lambda payload: "launcher"
        win_mod.WinSandboxBackend().wrap(["echo"], {}, [tmp_path], network_policy=NetworkPolicy.ASK)
        assert captured["block"] is True
    finally:
        win_mod._launcher_payload = orig
        win_mod.build_launcher_source = orig_build
