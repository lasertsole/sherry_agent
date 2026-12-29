"""Terminal exposes project `rg` via a per-session PATH shim.

The grep gate itself lives in the middleware layer (block + degrade); this
module only verifies the PATH shim injection and its project-binding scope.
"""

from __future__ import annotations

import os

import pytest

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
