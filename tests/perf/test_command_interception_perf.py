"""Perf guard: command interception stays linear in segment count."""

from __future__ import annotations

import pytest

from agent.security.command_interception import CommandContext, evaluate_command
from agent.security.command_interception.rules import clear_rules_cache
from tests.perf.bench import scaled

pytestmark = [pytest.mark.perf, pytest.mark.regression]


def test_command_interception_grows_linearly(tmp_path, monkeypatch):
    monkeypatch.setenv("SHERRY_COMMAND_RULES_PATH", str(tmp_path / "missing.json"))
    clear_rules_cache()
    ctx = CommandContext()
    base = "echo ok && " * 4 + "ls -la"

    scaled(
        "command_interception",
        lambda factor: evaluate_command(base * factor, ctx),
        ceiling_seconds=2.0,
    )
    clear_rules_cache()
