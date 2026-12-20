"""Task 2 tests: sandbox policy parsing, backend contract and platform dispatch.

Everything here is mocked -- no real sandbox probing (no bwrap / sandbox-exec /
restricted-token creation) is executed by THIS module. Platform identity is
faked via monkeypatched ``platform.system``; backends are stubbed by installing
fake modules into ``sys.modules`` (this also exercises the lazy-import contract
of ``get_backend``). The real Windows backend has its own end-to-end suite in
``test_sandbox_win.py``.
"""

from tests.agent.tools._helpers import attr

import platform
import subprocess
import sys
import types
from pathlib import Path

import pytest

from agent.tools.pub_base.sandbox import (
    SandboxBackend,
    SandboxPolicy,
    get_backend,
    parse_policy,
    read_policy,
)

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())


# --------------------------------------------------------------------------
# Stub backend helpers
# --------------------------------------------------------------------------


class ProbeRecorder:
    """Mutable probe-call counter shared with stub backends."""

    def __init__(self) -> None:
        self.count: int = 0


def _install_stub_backend(
    monkeypatch: pytest.MonkeyPatch,
    module_name: str,
    class_name: str,
    probe_result: bool = True,
) -> tuple[type, ProbeRecorder]:
    """Install a stub backend module into sys.modules and return (class, recorder).

    The stub's ``probe`` counts every call so tests can assert that OFF never
    probes. ``wrap`` is the identity transform -- sufficient for dispatch tests.
    """
    recorder = ProbeRecorder()

    class StubBackend:
        def probe(self) -> bool:
            recorder.count += 1
            return probe_result

        def wrap(self, cmd: list[str], env: dict) -> tuple[list[str], dict]:
            return cmd, env

    stub_module = types.ModuleType(module_name)
    setattr(stub_module, class_name, StubBackend)
    monkeypatch.setitem(sys.modules, module_name, stub_module)
    return StubBackend, recorder


def _mock_platform(monkeypatch: pytest.MonkeyPatch, system: str) -> None:
    monkeypatch.setattr(platform, "system", lambda: system)


# --------------------------------------------------------------------------
# parse_policy
# --------------------------------------------------------------------------


pytestmark = [pytest.mark.module]


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("required", SandboxPolicy.REQUIRED),
        ("auto", SandboxPolicy.AUTO),
        ("off", SandboxPolicy.OFF),
    ],
)
def test_parse_policy_three_states(raw: str, expected: SandboxPolicy):
    assert parse_policy(raw) is expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("  AUTO  ", SandboxPolicy.AUTO),
        ("Off", SandboxPolicy.OFF),
        ("\tRequired\n", SandboxPolicy.REQUIRED),
        ("OFF", SandboxPolicy.OFF),
    ],
)
def test_parse_policy_strips_and_lowers(raw: str, expected: SandboxPolicy):
    assert parse_policy(raw) is expected


def test_parse_policy_none_defaults_to_auto():
    assert parse_policy(None) is SandboxPolicy.AUTO


def test_parse_policy_unknown_raises_valueerror_listing_legal_values():
    with pytest.raises(ValueError) as exc_info:
        parse_policy("bogus")
    message = str(exc_info.value)
    assert "required" in message
    assert "auto" in message
    assert "off" in message


def test_parse_policy_returns_enum_members():
    for value in ("required", "auto", "off"):
        assert isinstance(parse_policy(value), SandboxPolicy)


# --------------------------------------------------------------------------
# read_policy
# --------------------------------------------------------------------------


def test_read_policy_default_auto_when_env_unset(monkeypatch):
    monkeypatch.delenv("SANDBOX_POLICY", raising=False)
    assert read_policy() is SandboxPolicy.AUTO


def test_read_policy_reads_env_on_every_call(monkeypatch):
    """No import-time caching: flipping the env var between calls must flip the result."""
    monkeypatch.setenv("SANDBOX_POLICY", "off")
    assert read_policy() is SandboxPolicy.OFF

    monkeypatch.setenv("SANDBOX_POLICY", "required")
    assert read_policy() is SandboxPolicy.REQUIRED

    monkeypatch.setenv("SANDBOX_POLICY", " AUTO ")
    assert read_policy() is SandboxPolicy.AUTO


def test_read_policy_strips_and_lowers_env_value(monkeypatch):
    monkeypatch.setenv("SANDBOX_POLICY", "  OFF  ")
    assert read_policy() is SandboxPolicy.OFF


# --------------------------------------------------------------------------
# SandboxBackend contract
# --------------------------------------------------------------------------


def test_sandbox_backend_is_abstract():
    with pytest.raises(TypeError):
        SandboxBackend()  # type: ignore[abstract]


def test_sandbox_backend_requires_probe_and_wrap():
    class Incomplete(SandboxBackend):
        def probe(self) -> bool:
            return True

    with pytest.raises(TypeError):
        Incomplete()  # type: ignore[abstract]  # intentionally abstract (wrap missing)


# --------------------------------------------------------------------------
# get_backend: platform dispatch (all mocked)
# --------------------------------------------------------------------------


def test_get_backend_linux_returns_bwrap_backend(monkeypatch):
    _mock_platform(monkeypatch, "Linux")
    stub_cls, recorder = _install_stub_backend(
        monkeypatch, "agent.tools.pub_base.sandbox_bwrap", "BwrapBackend"
    )
    backend = get_backend(SandboxPolicy.AUTO)
    assert isinstance(backend, stub_cls)
    # TWO probes by contract now: the composite Linux factory probes bwrap to
    # decide bwrap-vs-landlock, then get_backend probes the returned backend
    # (the real backend caches its probe, so the runtime cost is one subprocess).
    assert recorder.count == 2


def test_get_backend_darwin_returns_seatbelt_backend(monkeypatch):
    _mock_platform(monkeypatch, "Darwin")
    stub_cls, recorder = _install_stub_backend(
        monkeypatch, "agent.tools.pub_base.sandbox_seatbelt", "SeatbeltBackend"
    )
    backend = get_backend(SandboxPolicy.REQUIRED)
    assert isinstance(backend, stub_cls)
    assert recorder.count == 1


def test_get_backend_windows_returns_win_backend(monkeypatch):
    _mock_platform(monkeypatch, "Windows")
    stub_cls, recorder = _install_stub_backend(
        monkeypatch, "agent.tools.pub_base.sandbox_win", "WinSandboxBackend"
    )
    backend = get_backend(SandboxPolicy.AUTO)
    assert isinstance(backend, stub_cls)
    assert recorder.count == 1


def test_get_backend_windows_probe_fail_degrades_and_required_raises(monkeypatch):
    _mock_platform(monkeypatch, "Windows")
    _install_stub_backend(
        monkeypatch,
        "agent.tools.pub_base.sandbox_win",
        "WinSandboxBackend",
        probe_result=False,
    )
    assert get_backend(SandboxPolicy.AUTO) is None
    with pytest.raises(RuntimeError, match="Required sandbox unavailable on Windows"):
        get_backend(SandboxPolicy.REQUIRED)


def test_get_backend_unregistered_platform_returns_none_for_auto(monkeypatch):
    _mock_platform(monkeypatch, "FreeBSD")
    assert get_backend(SandboxPolicy.AUTO) is None
    with pytest.raises(RuntimeError, match="Required sandbox unavailable on FreeBSD"):
        get_backend(SandboxPolicy.REQUIRED)


# --------------------------------------------------------------------------
# get_backend: probe-failure semantics x 3 policies
# --------------------------------------------------------------------------


def _disable_landlock(monkeypatch) -> None:
    """The composite Linux factory falls back to landlock; the degrade tests
    must simulate a host where NEITHER backend is usable."""
    import agent.tools.pub_base.sandbox_landlock as landlock_module

    monkeypatch.setattr(landlock_module, "_probe_abi", lambda: 0)


def test_get_backend_required_probe_fail_raises(monkeypatch):
    _mock_platform(monkeypatch, "Linux")
    _disable_landlock(monkeypatch)
    _install_stub_backend(
        monkeypatch,
        "agent.tools.pub_base.sandbox_bwrap",
        "BwrapBackend",
        probe_result=False,
    )
    with pytest.raises(RuntimeError, match="Required sandbox unavailable on Linux"):
        get_backend(SandboxPolicy.REQUIRED)


def test_get_backend_auto_probe_fail_degrades_to_none(monkeypatch):
    _mock_platform(monkeypatch, "Linux")
    _disable_landlock(monkeypatch)
    _install_stub_backend(
        monkeypatch,
        "agent.tools.pub_base.sandbox_bwrap",
        "BwrapBackend",
        probe_result=False,
    )
    assert get_backend(SandboxPolicy.AUTO) is None  # degrade, no exception


def test_get_backend_bwrap_fail_falls_back_to_landlock(monkeypatch):
    """The composite Linux factory: a bwrap whose probe fails hands the call
    to the landlock backend when the kernel supports it (CI kernels do)."""
    _mock_platform(monkeypatch, "Linux")
    _install_stub_backend(
        monkeypatch,
        "agent.tools.pub_base.sandbox_bwrap",
        "BwrapBackend",
        probe_result=False,
    )
    import agent.tools.pub_base.sandbox_landlock as landlock_module

    monkeypatch.setattr(landlock_module, "_probe_abi", lambda: 3)
    # probe() now smoke-tests a real exec; stub it so this test stays about
    # the factory's fallback choice, not the host's sandbox capability.
    monkeypatch.setattr(landlock_module.LandlockBackend, "_probe_cache", True)
    backend = get_backend(SandboxPolicy.AUTO)
    assert isinstance(backend, landlock_module.LandlockBackend)


def test_get_backend_off_skips_probe_entirely(monkeypatch):
    _mock_platform(monkeypatch, "Linux")
    _install_stub_backend(
        monkeypatch,
        "agent.tools.pub_base.sandbox_bwrap",
        "BwrapBackend",
        probe_result=False,
    )
    assert get_backend(SandboxPolicy.OFF) is None


def test_get_backend_off_never_calls_probe(monkeypatch):
    _mock_platform(monkeypatch, "Linux")
    _, recorder = _install_stub_backend(
        monkeypatch, "agent.tools.pub_base.sandbox_bwrap", "BwrapBackend"
    )
    get_backend(SandboxPolicy.OFF)
    assert recorder.count == 0


# --------------------------------------------------------------------------
# get_backend: lazy-import robustness (backend modules may not exist yet)
# --------------------------------------------------------------------------


def test_get_backend_import_error_treated_as_unavailable_auto(monkeypatch):
    """sysmodules entry None => 'from x import y' raises ImportError; AUTO must
    degrade to None instead of crashing."""
    _mock_platform(monkeypatch, "Linux")
    _disable_landlock(monkeypatch)
    monkeypatch.setitem(sys.modules, "agent.tools.pub_base.sandbox_bwrap", None)
    assert get_backend(SandboxPolicy.AUTO) is None


def test_get_backend_import_error_required_raises(monkeypatch):
    _mock_platform(monkeypatch, "Linux")
    _disable_landlock(monkeypatch)
    monkeypatch.setitem(sys.modules, "agent.tools.pub_base.sandbox_bwrap", None)
    with pytest.raises(RuntimeError, match="Required sandbox unavailable on Linux"):
        get_backend(SandboxPolicy.REQUIRED)


# --------------------------------------------------------------------------
# .env (tracked config) documentation
# --------------------------------------------------------------------------


def _shipped_env_text() -> str:
    """The SHIPPED ``.env``: the committed copy when the working tree is overridden.

    ``.env`` is tracked now, so a developer (or a host without a usable sandbox
    backend) may legitimately override a value in place. The default this test
    pins is the one the repo SHIPS, so the committed copy wins when git can
    produce it; a non-git checkout falls back to the working tree.
    """
    try:
        committed = subprocess.run(
            ["git", "show", "HEAD:.env"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        committed = ""
    if committed.strip():
        return committed
    return (REPO_ROOT / ".env").read_text(encoding="utf-8")


def test_env_contains_sandbox_policy_line():
    content = _shipped_env_text()
    matching = [line for line in content.splitlines() if line.strip().startswith("SANDBOX_POLICY")]
    assert matching, "SANDBOX_POLICY missing from .env"
    line = matching[-1].strip()
    # Shipped default is `auto`: a host whose backend probe fails (no bwrap
    # package, a hardened macOS profile, a Windows account that cannot create a
    # restricted token) degrades to unsandboxed instead of refusing every
    # command. `required` stays the fail-closed setting for a server deployment.
    assert line.replace(" ", "") == "SANDBOX_POLICY=auto"
    # semantics documented in the comment block, including the auto warning
    lowered = content.lower()
    assert "required" in lowered and "auto" in lowered and "off" in lowered
    assert "unsandboxed" in lowered


# --------------------------------------------------------------------------
# Backend registry (2026-11-09 audit M5)
# --------------------------------------------------------------------------


class _RegistryFakeBackend(SandboxBackend):
    def __init__(self, *, usable: bool = True) -> None:
        self.usable = usable

    def probe(self) -> bool:
        return self.usable

    def wrap(self, cmd, env, writable_roots, *, allow_network=False):
        return cmd, env


def test_get_backend_uses_a_registered_platform_factory(monkeypatch):
    import agent.tools.pub_base.sandbox as sandbox_module

    monkeypatch.setattr(sandbox_module.platform, "system", lambda: "TestOS")
    monkeypatch.setitem(sandbox_module._BACKEND_FACTORIES, "TestOS", lambda: _RegistryFakeBackend())

    backend = get_backend(SandboxPolicy.AUTO)

    assert isinstance(backend, _RegistryFakeBackend)


def test_a_registered_factory_that_cannot_import_degrades(monkeypatch):
    import agent.tools.pub_base.sandbox as sandbox_module

    def broken_factory():
        raise ImportError("backend module missing")

    monkeypatch.setattr(sandbox_module.platform, "system", lambda: "TestOS")
    monkeypatch.setitem(sandbox_module._BACKEND_FACTORIES, "TestOS", broken_factory)

    assert get_backend(SandboxPolicy.AUTO) is None
    with pytest.raises(RuntimeError, match="Required sandbox unavailable on TestOS"):
        get_backend(SandboxPolicy.REQUIRED)


def test_duplicate_registration_is_refused_unless_replaced():
    import agent.tools.pub_base.sandbox as sandbox_module

    name = "TestDuplicateOS"
    sandbox_module.register_sandbox_backend(name, lambda: _RegistryFakeBackend())
    try:
        with pytest.raises(ValueError, match="already registered"):
            sandbox_module.register_sandbox_backend(name, lambda: _RegistryFakeBackend())
        sandbox_module.register_sandbox_backend(
            name, lambda: _RegistryFakeBackend(usable=False), replace=True
        )
        assert attr(sandbox_module._BACKEND_FACTORIES[name](), "usable") is False
    finally:
        sandbox_module._BACKEND_FACTORIES.pop(name, None)
