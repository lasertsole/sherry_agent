"""Capability model tests: deny by default, explicit glob/prefix grants."""

from __future__ import annotations

import pytest
from pathlib import Path

from agent.tools.wasm_plugin.security import (
    Capabilities,
    CapabilityDeniedError,
    path_allowed,
    preopen_roots,
    require_env,
    require_path,
    require_url,
)
from config.path import validate_expert_id

pytestmark = [pytest.mark.unit]


def test_capabilities_default_to_empty() -> None:
    caps = Capabilities.from_manifest({})
    assert caps == Capabilities((), (), (), ())


def test_capabilities_parse_all_kinds() -> None:
    caps = Capabilities.from_manifest(
        {
            "capabilities": {
                "fs_read": ["/src/**"],
                "fs_write": [],
                "http": ["https://api.example.com/"],
                "env": ["PROJECT_DIR"],
            }
        }
    )
    assert caps.fs_read == ("/src/**",)
    assert caps.http == ("https://api.example.com/",)
    assert caps.env == ("PROJECT_DIR",)


def test_capabilities_reject_non_mapping() -> None:
    with pytest.raises(CapabilityDeniedError):
        Capabilities.from_manifest({"capabilities": ["fs_read"]})


@pytest.mark.parametrize(
    "path",
    ["/etc/passwd", "/src/../secret", "relative/path", "", "/src/evil\x00.txt"],
)
def test_require_path_denies_outside_grant(path: str) -> None:
    with pytest.raises(CapabilityDeniedError):
        require_path(path, ("/src/**",), action="fs_read")


@pytest.mark.parametrize(
    "path",
    ["/src/main.py", "/src/a/b/deep.rs", "/src/x.txt"],
)
def test_require_path_allows_inside_glob(path: str) -> None:
    assert require_path(path, ("/src/**",), action="fs_read") == path


def test_star_does_not_cross_directory_boundary() -> None:
    assert path_allowed("/src/main.py", ("/src/*.py",))
    assert not path_allowed("/src/nested/main.py", ("/src/*.py",))


def test_exact_file_grant() -> None:
    assert require_path("/src/data.txt", ("/src/data.txt",), action="fs_read")
    with pytest.raises(CapabilityDeniedError):
        require_path("/src/other.txt", ("/src/data.txt",), action="fs_read")


def test_require_url_scheme_and_prefix() -> None:
    assert require_url("https://api.example.com/v1", ("https://api.example.com/",))
    for url in ("file:///etc/passwd", "https://evil.com/v1", "javascript:alert(1)"):
        with pytest.raises(CapabilityDeniedError):
            require_url(url, ("https://api.example.com/",))


def test_require_env_whitelist() -> None:
    assert require_env("PROJECT_DIR", ("PROJECT_DIR",)) == "PROJECT_DIR"
    with pytest.raises(CapabilityDeniedError):
        require_env("SECRET_KEY", ("PROJECT_DIR",))


def test_preopen_roots_uses_longest_literal_prefix(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    roots = preopen_roots(("/src/**/*.py",), tmp_path)
    assert roots == ((src, "/src"),)


def test_preopen_roots_skips_file_level_grants(tmp_path: Path) -> None:
    (tmp_path / "data.txt").write_text("x")
    assert preopen_roots(("/data.txt",), tmp_path) == ()


def test_preopen_roots_refuses_root_wildcard(tmp_path: Path) -> None:
    with pytest.raises(CapabilityDeniedError):
        preopen_roots(("/**",), tmp_path)


def test_preopen_roots_rejects_escape(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"outside-{tmp_path.name}"
    outside.mkdir(exist_ok=True)
    (tmp_path / "src").mkdir()
    with pytest.raises(ValueError):
        preopen_roots(("../*",), tmp_path)


def test_plugin_name_whitelist() -> None:
    assert validate_expert_id("ast-analyzer_1") == "ast-analyzer_1"
    with pytest.raises(ValueError):
        validate_expert_id("../escape")
