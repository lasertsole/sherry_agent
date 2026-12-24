"""Hermetic tests for DeepSWE task discovery, validation, and patch capture."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from evals.deepswe import instances

pytestmark = [pytest.mark.unit]

_TOML = """\
schema_version = "1.3"
[metadata]
task_id = "{task_id}"
repository_url = "https://example.test/repo"
base_commit_hash = "{base}"
language = "python"
[verifier]
timeout_sec = 60.0
network_mode = "no-network"
[verifier.environment]
build_timeout_sec = 120.0
[environment]
docker_image = "example/image:tag"
"""


def _make_task(root: Path, task_id: str = "demo-task", base: str = "abc123") -> Path:
    task = root / task_id
    (task / "tests").mkdir(parents=True)
    (task / "solution").mkdir()
    (task / "task.toml").write_text(_TOML.format(task_id=task_id, base=base), encoding="utf-8")
    (task / "instruction.md").write_text("Fix the demo bug.", encoding="utf-8")
    for name in ("Dockerfile", "test.sh", "grader.py", "config.json"):
        (task / "tests" / name).write_text("{}", encoding="utf-8")
    (task / "solution" / "solution.patch").write_text("diff --git a/x b/x\n", encoding="utf-8")
    return task


def test_task_instruction_normalizes_conflicting_commit_boilerplate():
    from types import SimpleNamespace

    from evals.deepswe import suite

    task = SimpleNamespace(
        instruction=(
            "Fix the demo bug.\n\n"
            "IMPORTANT: Please work on this in a new branch from main and "
            "commit everything when you are done.\n"
        )
    )

    cleaned = suite._task_instruction(task)

    assert "Fix the demo bug." in cleaned
    assert "new branch from main" not in cleaned
    assert "commit everything" not in cleaned
    assert "uncommitted" in cleaned
    assert not any("commit everything" in item for item in suite._acceptance_checklist(cleaned))


def test_parse_and_validate_task(tmp_path: Path):
    _make_task(tmp_path)

    task = instances.parse_task(tmp_path / "demo-task")
    instances.validate(task)

    assert task.task_id == "demo-task"
    assert task.repo == "https://example.test/repo"
    assert task.base_commit == "abc123"
    assert task.language == "python"
    assert task.image == "example/image:tag"
    assert task.verifier_network == "no-network"
    assert task.verifier_timeout_s == 60.0
    assert task.build_timeout_s == 120.0
    assert task.instruction == "Fix the demo bug."
    assert task.gold_patch.startswith("diff --git")


def test_validate_refuses_missing_harness_inputs(tmp_path: Path):
    task_dir = _make_task(tmp_path)
    (task_dir / "tests" / "grader.py").unlink()

    task = instances.parse_task(task_dir)

    with pytest.raises(ValueError, match="grader.py"):
        instances.validate(task)


def test_load_and_select_preserves_order(tmp_path: Path):
    _make_task(tmp_path, "alpha")
    _make_task(tmp_path, "beta")

    tasks = instances.load_tasks(tmp_path)
    selected = instances.select(tasks, ("beta", "alpha"))

    assert [task.task_id for task in selected] == ["beta", "alpha"]


def test_select_rejects_unknown_task(tmp_path: Path):
    _make_task(tmp_path)
    tasks = instances.load_tasks(tmp_path)

    with pytest.raises(KeyError, match="unknown"):
        instances.select(tasks, ("nope",))


def test_agent_patch_covers_tracked_and_untracked(tmp_path: Path):
    from evals.deepswe.suite import _agent_patch

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "eval@example.test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Eval"], cwd=repo, check=True)
    tracked = repo / "tracked.py"
    tracked.write_text("value = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()

    tracked.write_text("value = 2\n", encoding="utf-8")
    (repo / "new_file.py").write_text("added = True\n", encoding="utf-8")

    patch = _agent_patch(repo, base)

    assert "tracked.py" in patch and "new_file.py" in patch
    assert "-value = 1" in patch and "+value = 2" in patch


def test_agent_patch_ignores_an_ignored_sherry_runtime_dir(tmp_path: Path):
    from evals.deepswe.suite import _agent_patch

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "eval@example.test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Eval"], cwd=repo, check=True)
    (repo / "a.go").write_text("package a\n", encoding="utf-8")
    (repo / ".gitignore").write_text(".sherry\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.go", ".gitignore"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    (repo / ".sherry" / "shadow-git").mkdir(parents=True)
    (repo / ".sherry" / "shadow-git" / "HEAD").write_text("ref\n", encoding="utf-8")
    (repo / "a.go").write_text("package a\n\n// changed\n", encoding="utf-8")

    patch = _agent_patch(repo, base)

    assert "a.go" in patch
    assert ".sherry" not in patch


def test_dry_run_cli_with_local_task_tree(tmp_path: Path):
    _make_task(tmp_path / "tasks")
    env = {
        **dict(os.environ),
        "DEEPSWE_TASKS_DIR": str(tmp_path),
        "SHERRY_EVAL_DEEPSWE_CHILD": "1",
    }
    repo = Path(__file__).resolve().parents[2]

    completed = subprocess.run(
        [sys.executable, "evals/deepswe/suite.py", "--dry-run", "demo-task"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert completed.returncode == 0, completed.stderr
    assert "dry-run ok: demo-task" in completed.stdout


def test_l1_ids_are_unique_and_every_task_may_extract():
    from evals.deepswe import suite

    assert len(suite.L1_TASK_IDS) == 12
    assert len(set(suite.L1_TASK_IDS)) == 12
    assert suite.L1_TASK_IDS[0] == "actionlint-action-pinning-lint"
    assert suite.L1_TASK_IDS[-1] == "pest-character-class-coalescing"

    assert suite.is_l1_task(suite.L1_TASK_IDS[0]) is True
    assert suite.is_l1_task("some-l2-task") is False
    # Extraction is no longer restricted to the L1 slice.
    assert suite.resolve_experience_extraction(suite.L1_TASK_IDS[0], True) is True
    assert suite.resolve_experience_extraction(suite.L1_TASK_IDS[0], False) is False
    assert suite.resolve_experience_extraction("some-l2-task", True) is True
    assert suite.resolve_experience_extraction("some-l2-task", False) is False


def test_l1_cli_selects_only_the_12_task_set(tmp_path: Path):
    from evals.deepswe import suite

    for task_id in suite.L1_TASK_IDS:
        _make_task(tmp_path / "tasks", task_id)
    _make_task(tmp_path / "tasks", "l2-only-task")
    env = {
        **dict(os.environ),
        "DEEPSWE_TASKS_DIR": str(tmp_path),
        "SHERRY_EVAL_DEEPSWE_CHILD": "1",
    }
    repo = Path(__file__).resolve().parents[2]

    completed = subprocess.run(
        [sys.executable, "evals/deepswe/suite.py", "--l1", "--dry-run"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert completed.returncode == 0, completed.stderr
    assert "dry-run ok: actionlint-action-pinning-lint" in completed.stdout
    assert "dry-run ok: pest-character-class-coalescing" in completed.stdout
    assert "l2-only-task" not in completed.stdout


def test_runner_registers_both_suites():
    from evals.evals import SUITES

    assert SUITES["deepswe"] == "evals.deepswe.suite"
    assert SUITES["terminal_bench"] == "evals.terminal_bench.suite"


def test_agent_patch_excludes_sherry_runtime_state(tmp_path: Path):
    from evals.deepswe.suite import _agent_patch

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "eval@example.test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Eval"], cwd=repo, check=True)
    (repo / "a.go").write_text("package a\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.go"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    (repo / ".sherry" / "codeintel").mkdir(parents=True)
    (repo / ".sherry" / "codeintel" / "index.db").write_bytes(b"binary-state")
    (repo / "a.go").write_text("package a\n\n// changed\n", encoding="utf-8")

    patch = _agent_patch(repo, base)

    assert "a.go" in patch
    assert ".sherry" not in patch
