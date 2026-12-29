"""Business invariants of the human-in-the-loop approval defaults.

Auto-edit never asks for a file change, so the ask-once reminder is opt-in and
limited to mutation surfaces with no other gate. YOLO must still deny access to
credential material in the user's home directory.
"""

import pytest

from config.features.agent_side.hitl_defaults import HITL_DEFAULTS

pytestmark = [pytest.mark.unit]


def test_auto_edit_does_not_ask_on_first_call_by_default():
    """The ask-once reminder is an opt-in layer on top of the auto-edit mode."""
    assert HITL_DEFAULTS["first_call_confirmation_enabled"] is False


def test_confirmation_tools_cover_the_ungated_file_mutations():
    """The listed tools are exactly the mutation surfaces no other gate intercepts."""
    tools = set(HITL_DEFAULTS["first_call_confirmation_tools"])
    assert {"write_file", "patch_file"} <= tools


def test_confirmation_tools_exclude_tools_with_their_own_gates():
    """Terminal/Python keep their command and sandbox gates; listing them duplicates work."""
    tools = set(HITL_DEFAULTS["first_call_confirmation_tools"])
    assert {"terminal", "python_repl"}.isdisjoint(tools)


def test_deny_paths_are_nonempty_home_relative_and_unique():
    """Every security-floor path is expanded from the home directory at check time."""
    paths = HITL_DEFAULTS["yolo_deny_paths"]
    assert paths
    assert all(path.startswith("~/") for path in paths)
    assert len(paths) == len(set(paths))


def test_deny_paths_cover_the_credential_floor():
    """YOLO may not unlock SSH, cloud, GPG or env credentials."""
    paths = set(HITL_DEFAULTS["yolo_deny_paths"])
    assert {"~/.ssh/", "~/.aws/", "~/.gnupg/", "~/.env"} <= paths
