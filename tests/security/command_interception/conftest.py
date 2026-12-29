from __future__ import annotations

import pytest

from agent.security.command_interception.rules import clear_rules_cache


@pytest.fixture(autouse=True)
def _isolate_user_rules(tmp_path, monkeypatch):
    """Keep the developer's real command_rules.json out of engine tests."""
    monkeypatch.setenv("SHERRY_COMMAND_RULES_PATH", str(tmp_path / "missing-rules.json"))
    clear_rules_cache()
    yield
    clear_rules_cache()
