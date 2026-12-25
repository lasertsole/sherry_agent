"""Hard-deny floor: newly covered system and home credential paths."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent.middlewares.path_guard.core import _is_hard_denied, _screen_command_paths

pytestmark = [pytest.mark.unit]


@pytest.mark.parametrize(
    "path",
    [
        "/etc/passwd",
        "/etc/shadow",
        "/etc/sudoers",
        "/proc/self/environ",
        "/proc/self/cmdline",
    ],
)
def test_exact_system_deny_files_are_blocked(path: str) -> None:
    assert _is_hard_denied(Path(path)) is True


@pytest.mark.parametrize(
    "path",
    [
        "/etc/ssh/ssh_host_rsa_key",
        "/etc/ssh/sshd_config",
        "/proc/self/fd/3",
    ],
)
def test_system_deny_directory_prefixes_are_blocked(path: str) -> None:
    assert _is_hard_denied(Path(path)) is True


@pytest.mark.parametrize(
    "suffix",
    [
        ".ssh/id_rsa",
        ".aws/credentials",
        ".gnupg/private-keys-v1.d/key",
        ".config/gcloud/application_default_credentials.json",
        ".env",
        ".gitconfig",
        ".npmrc",
        ".pypirc",
        ".kube/config",
        ".docker/config.json",
        ".netrc",
        ".pgpass",
        ".config/github-copilot/config.json",
    ],
)
def test_existing_and_new_yolo_deny_paths_are_blocked(suffix: str) -> None:
    assert _is_hard_denied(Path.home() / suffix) is True


@pytest.mark.parametrize(
    "path",
    [
        "/etc/hosts",
        "/proc/cpuinfo",
        "/tmp/notes.txt",
    ],
)
def test_normal_system_paths_are_allowed(path: str) -> None:
    assert _is_hard_denied(Path(path)) is False


def test_normal_home_path_is_allowed() -> None:
    assert _is_hard_denied(Path.home() / "public" / "notes.txt") is False


def test_command_screen_covers_new_deny_paths() -> None:
    assert _screen_command_paths("cat /proc/self/environ") is not None
    assert _screen_command_paths("cat ~/.kube/config") is not None
    assert _screen_command_paths("cat /etc/hosts") is None
