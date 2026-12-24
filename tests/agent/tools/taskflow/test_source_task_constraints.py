"""Hard-constraint extraction and tail preservation for source tasks."""

from __future__ import annotations

import pytest

from agent.tools.taskflow.tools._source_task import (
    SOURCE_TASK_MAX_CHARS,
    read_current_user_task,
    split_source_task,
)

pytestmark = [pytest.mark.unit]


def test_split_source_task_extracts_wrapper_tail_constraints():
    source = (
        "Implement the parser changes.\n"
        "\n---\n"
        "- There is no internet access.\n"
        "- Do not modify test files and do not run `git commit`.\n"
        "- Only modify json.ts.\n"
        "- Complete the task; do not ask questions.\n"
    )

    core, constraints = split_source_task(source)

    assert core == "Implement the parser changes."
    assert any("Do not modify test files" in item for item in constraints)
    assert any("do not run `git commit`" in item for item in constraints)
    assert any("Only modify json.ts" in item for item in constraints)
    assert all("There is no internet access" not in item for item in constraints)


def test_split_source_task_dedupes_and_keeps_chinese_constraints():
    source = "修复解析器。\n---\n- 不要修改测试文件\n- 不要修改测试文件\n- 不得提交代码\n"

    _, constraints = split_source_task(source)

    assert constraints.count("不要修改测试文件") == 1
    assert "不得提交代码" in constraints


def test_read_current_user_task_preserves_constraint_tail_over_cap(monkeypatch):
    from context_engine.store import core as store_core

    long_instruction = "Fix the recursive schema handling. " + "detail " * 4000
    source = f"{long_instruction}\n---\n- Do not modify test files and do not run `git commit`.\n"
    assert len(source) > SOURCE_TASK_MAX_CHARS
    monkeypatch.setattr(
        store_core,
        "get_latest_user_message",
        lambda _sid: {"role": "human", "origin": "user", "content": source},
    )

    stored = read_current_user_task("sess-long")

    assert len(stored) <= SOURCE_TASK_MAX_CHARS
    core, constraints = split_source_task(stored)
    assert core.startswith("Fix the recursive schema handling.")
    assert any("Do not modify test files" in item for item in constraints)
