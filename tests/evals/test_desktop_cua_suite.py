"""Unit tests for the product desktop CUA eval suite and verifiers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from evals.desktop_cua import fixtures, suite
from evals.desktop_cua import verifiers
from evals.desktop_cua.fixtures import (
    BACKEND_REQUIREMENTS,
    BUILTIN_TASKS,
    GROUPS,
    VERIFIER_KINDS,
    DesktopTask,
    load_dataset,
)

pytestmark = [pytest.mark.unit]


class FakeService:
    """Small stand-in for the desktop service's read-only methods."""

    def __init__(
        self,
        windows: str = "windows for Sherry Notes (1):\n  [101] Sherry Notes",
        state: str = "app: Sherry Notes\n  [e1] tag=button «Save»\n  [e2] tag=edit «Body»",
        checked: str = "desktop check_state: visible=true",
    ) -> None:
        self.windows = windows
        self.state = state
        self.checked = checked
        self.calls: list[tuple[str, ...]] = []

    async def list_windows(self, app: str) -> str:
        self.calls.append(("list_windows", app))
        return self.windows

    async def get_state(self, app: str) -> str:
        self.calls.append(("get_state", app))
        return self.state

    async def check_state(self, app: str, index: int, target: str) -> str:
        self.calls.append(("check_state", app, str(index), target))
        return self.checked


def _record(task: DesktopTask) -> dict[str, Any]:
    return {
        "task_id": task.task_id,
        "group": task.group,
        "app": task.app,
        "instruction": task.instruction,
        "setup": task.setup,
        "verifier": task.verifier,
        "timeout_s": task.timeout_s,
        "backend_requirement": task.backend_requirement,
    }


def test_environment_info_semantic_ready_per_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.util
    import sys

    for platform_name, required in (("win32", "pywinauto"), ("darwin", "atomacos")):
        monkeypatch.setattr(sys, "platform", platform_name)
        monkeypatch.setattr(
            importlib.util,
            "find_spec",
            lambda name, _required=required: object() if name == _required else None,
        )
        info = suite.environment_info()
        assert info["semantic_ready"] is True
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(importlib.util, "find_spec", lambda _name: None)
    assert suite.environment_info()["semantic_ready"] is False


def test_minimal_openbox_config_has_no_launchers(tmp_path: Path) -> None:
    from scripts.dev.desktop_cua_env import _write_minimal_openbox_config

    rc = _write_minimal_openbox_config(tmp_path / "openbox")
    menu = (tmp_path / "openbox" / "menu.xml").read_text(encoding="utf-8")
    config = rc.read_text(encoding="utf-8")
    assert "qterminal" not in menu.lower()
    assert "pcmanfm" not in menu.lower()
    assert "root-menu" not in menu
    assert "<file>" in config and str(tmp_path / "openbox" / "menu.xml") in config


def test_semantic_tasks_launch_the_platform_accessibility_fixture() -> None:
    expected_module = fixtures.semantic_fixture_module()
    semantic = [task for task in BUILTIN_TASKS if task.backend_requirement == "semantic"]
    assert semantic
    for task in semantic:
        launch = " ".join(str(part) for part in task.setup.get("launch") or [])
        assert expected_module in launch
    pixel = [task for task in BUILTIN_TASKS if task.backend_requirement != "semantic"]
    assert pixel
    for task in pixel:
        launch = " ".join(str(part) for part in task.setup.get("launch") or [])
        assert "evals.desktop_cua.fixture_app" in launch
    assert fixtures.semantic_fixture_module("linux") == "evals.desktop_cua.fixture_gtk"
    assert fixtures.semantic_fixture_module("win32") == "evals.desktop_cua.fixture_win32"
    assert fixtures.semantic_fixture_module("darwin") == "evals.desktop_cua.fixture_macos"
    two_window = next(t for t in BUILTIN_TASKS if t.task_id == "desktop-e2e-two-window")
    assert "verify the saved file" not in two_window.instruction.lower()
    assert "do not open a terminal" in suite._PROMPT.lower()


def test_builtin_tasks_cover_groups_verifiers_and_all_actions() -> None:
    assert len(BUILTIN_TASKS) >= 15
    assert {task.group for task in BUILTIN_TASKS} == set(GROUPS)
    assert {task.verifier["kind"] for task in BUILTIN_TASKS} == set(VERIFIER_KINDS)
    assert {task.backend_requirement for task in BUILTIN_TASKS} == set(BACKEND_REQUIREMENTS)
    instructions = " ".join(task.instruction for task in BUILTIN_TASKS).lower()
    actions = (
        "screenshot",
        "get_state",
        "click",
        "drag",
        "type",
        "press_key",
        "scroll",
        "list_apps",
        "list_windows",
        "focus_app",
        "set_value",
        "check_state",
    )
    for action in actions:
        assert action in instructions
    assert len({task.task_id for task in BUILTIN_TASKS}) == len(BUILTIN_TASKS)


def test_desktop_only_tool_gate_filters_and_rejects() -> None:
    from types import SimpleNamespace

    class Request:
        def __init__(self, tools):
            self.tools = tools

        def override(self, **kwargs):
            return Request(kwargs["tools"])

    tools = [
        SimpleNamespace(name="desktop"),
        SimpleNamespace(name="terminal"),
        SimpleNamespace(name="read_file"),
    ]
    filtered = suite.DesktopOnlyToolGate._filtered_tools(Request(tools))
    assert [tool.name for tool in filtered.tools] == ["desktop"]
    rejection = suite.DesktopOnlyToolGate._rejection(
        SimpleNamespace(tool_call={"name": "terminal", "id": "c1"})
    )
    assert rejection is not None and rejection.status == "error"
    assert (
        suite.DesktopOnlyToolGate._rejection(
            SimpleNamespace(tool_call={"name": "desktop", "id": "c2"})
        )
        is None
    )


def test_load_dataset_roundtrip_and_fail_closed_validation(tmp_path: Path) -> None:
    path = tmp_path / "tasks.json"
    path.write_text(json.dumps([_record(BUILTIN_TASKS[0])]), encoding="utf-8")
    loaded = load_dataset(path)
    assert loaded[0].task_id == BUILTIN_TASKS[0].task_id

    for mutate, pattern in (
        (lambda item: item.update(group="unknown"), "unknown group"),
        (lambda item: item.update(backend_requirement="semantic2"), "backend_requirement"),
        (lambda item: item.update(verifier={"kind": "telepathy"}), "unknown verifier"),
        (lambda item: item.update(verifier={"kind": "artifact"}), "needs path"),
        (lambda item: item.update(app=""), "app and instruction"),
    ):
        broken = _record(BUILTIN_TASKS[0])
        mutate(broken)
        path.write_text(json.dumps([broken]), encoding="utf-8")
        with pytest.raises(ValueError, match=pattern):
            load_dataset(path)

    duplicate = [_record(BUILTIN_TASKS[0]), _record(BUILTIN_TASKS[0])]
    path.write_text(json.dumps(duplicate), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate task_id"):
        load_dataset(path)


def test_verify_artifact_checks_existence_pattern_contains_and_equality(tmp_path: Path) -> None:
    target = tmp_path / "note.txt"
    target.write_text("Weekly review ready\nsecond line", encoding="utf-8")
    ok = verifiers.verify_artifact(
        {"kind": "artifact", "path": "{workspace}/note.txt", "pattern": "Weekly"}, tmp_path
    )
    assert ok.status == "verified" and ok.verified
    assert verifiers.verify_artifact({"kind": "artifact", "path": "note.txt"}, tmp_path).verified
    missing = verifiers.verify_artifact({"kind": "artifact", "path": "nope.txt"}, tmp_path)
    assert missing.status == "failed"
    mismatch = verifiers.verify_artifact(
        {"kind": "artifact", "path": "note.txt", "pattern": "absent"}, tmp_path
    )
    assert mismatch.status == "failed"
    contains = verifiers.verify_artifact(
        {"kind": "artifact", "path": "note.txt", "content_contains": "second line"}, tmp_path
    )
    assert contains.verified
    exact = verifiers.verify_artifact(
        {"kind": "artifact", "path": "note.txt", "content_equals": "wrong"}, tmp_path
    )
    assert not exact.verified
    too_big = tmp_path / "big.txt"
    too_big.write_text("x" * (verifiers._MAX_ARTIFACT_BYTES + 1), encoding="utf-8")
    assert not verifiers.verify_artifact({"kind": "artifact", "path": "big.txt"}, tmp_path).verified


@pytest.mark.asyncio
async def test_verify_window_title_and_check_state() -> None:
    service = FakeService()
    title = await verifiers.verify_window_title(
        {"kind": "window_title", "app": "Sherry Notes", "expect": {"title_contains": "sherry"}},
        service,
    )
    assert title.verified
    assert title.evidence["titles"] == ["Sherry Notes"]
    missing_title = await verifiers.verify_window_title(
        {"kind": "window_title", "app": "Sherry Notes", "expect": {"title_contains": "Other"}},
        service,
    )
    assert missing_title.status == "failed"

    state = await verifiers.verify_check_state(
        {
            "kind": "check_state",
            "app": "Sherry Notes",
            "expect": {"state_contains": ["Save"], "min_elements": 2},
        },
        service,
    )
    assert state.verified
    too_few = await verifiers.verify_check_state(
        {"kind": "check_state", "app": "Sherry Notes", "expect": {"min_elements": 5}},
        service,
    )
    assert too_few.status == "failed"
    indexed = await verifiers.verify_check_state(
        {
            "kind": "check_state",
            "app": "Sherry Notes",
            "expect": {"index": 1, "state_target": "visible"},
        },
        service,
    )
    assert indexed.verified
    false_state = await verifiers.verify_check_state(
        {"kind": "check_state", "app": "Sherry Notes", "expect": {"index": 1}},
        FakeService(checked="desktop check_state: visible=false"),
    )
    assert false_state.status == "failed"


@pytest.mark.asyncio
async def test_verify_task_fails_closed_on_unknown_or_missing_semantic(tmp_path: Path) -> None:
    semantic_task = DesktopTask(
        task_id="t-semantic",
        group="observe",
        app="Notes",
        instruction="read state",
        verifier={"kind": "check_state", "app": "Notes", "expect": {"min_elements": 1}},
        backend_requirement="semantic",
    )
    unjudged = await verifiers.verify_task(
        semantic_task, tmp_path, service=FakeService(), semantic_available=False
    )
    assert unjudged.status == "unjudged"
    assert not unjudged.verified

    unknown = DesktopTask(
        task_id="t-unknown",
        group="observe",
        app="Notes",
        instruction="do something",
        verifier={"kind": "telepathy"},
        backend_requirement="pixel_ok",
    )
    failed = await verifiers.verify_task(unknown, tmp_path, service=FakeService())
    assert failed.status == "failed"
    assert not failed.verified


def test_parse_args_and_dry_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    options = suite._parse_args(
        ["--dry-run", "--backend", "pixel", "--tasks", "desktop-type-save", "--timeout", "120"]
    )
    assert options["dry_run"] is True
    assert options["backend"] == "pixel"
    assert options["tasks"] == ["desktop-type-save"]
    assert options["timeout"] == 120.0
    with pytest.raises(SystemExit):
        suite._parse_args(["--unknown-flag"])
    report = suite.main(["--dry-run", "--tasks", "desktop-type-save,desktop-observe-apps"])
    assert report["dry_run"] is True
    assert [row["task_id"] for row in report["tasks"]] == [
        "desktop-type-save",
        "desktop-observe-apps",
    ]
    out = capsys.readouterr().out
    assert "dry-run ok: desktop-type-save" in out
    assert "dry-run" in out
    with pytest.raises(SystemExit) as exc:
        suite.main(["--dataset", str(tmp_path / "missing.jsonl")])
    assert exc.value.code == 3
    with pytest.raises(SystemExit):
        suite._parse_args(["--tasks"])
    with pytest.raises(SystemExit):
        suite._parse_args(["--bogus"])
    selected = suite._select(list(BUILTIN_TASKS), {"tasks": ["desktop-type-save"], "batch": None})
    assert [task.task_id for task in selected] == ["desktop-type-save"]


def test_setup_helpers_and_report_shape(tmp_path: Path) -> None:
    task = BUILTIN_TASKS[0]
    workspace = tmp_path / "ws"
    workspace.mkdir()
    command = suite._expand_launch(list(task.setup["launch"]), workspace)
    assert "{workspace}" not in " ".join(command)
    assert str(workspace) in command[-1]
    suite._seed_setup_files({"seed_files": {"notes/a.txt": "hello", "empty.txt": ""}}, workspace)
    assert (workspace / "notes/a.txt").read_text(encoding="utf-8") == "hello"
    assert (workspace / "empty.txt").is_file()
    environment = suite.environment_info("pixel")
    assert environment["backend_hint"] == "pixel"
    assert "pyautogui" in environment["modules"]
    report = suite._build_report(
        run_id="run1",
        results_dir=tmp_path,
        dataset_label="builtin",
        tasks=list(BUILTIN_TASKS[:3]),
        results=[
            {
                "id": "a",
                "status": "verified",
                "resolved": True,
                "duration_s": 1.0,
                "tokens": {},
            },
            {
                "id": "b",
                "status": "failed",
                "resolved": False,
                "duration_s": 2.0,
                "tokens": {},
            },
            {
                "id": "c",
                "status": "unjudged",
                "resolved": False,
                "duration_s": 0.1,
                "tokens": {},
            },
        ],
        backend_name="pixel",
        semantic_available=False,
        started=__import__("time").monotonic() - 1,
        options={"backend": "pixel"},
    )
    aggregate = report["aggregate"]
    assert aggregate["tasks_total"] == 3
    assert aggregate["verified"] == 1
    assert aggregate["n_of_m"] == "1 of 3"
    assert report["benchmark"]["approval_disabled"] is True
    assert report["benchmark"]["auto_screenshot"] is True
    assert report["benchmark"]["allowed_tools"] == ["desktop"]
    assert "token_summary" in report
    assert report["token_summary"]["total_tokens"] == 0
    assert report["unjudged_tasks"] == ["c"]
    assert fixtures.SUITE == "desktop_cua"
