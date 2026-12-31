"""Task schema and built-in fixtures for the product desktop CUA eval.

The built-in tasks drive a small Tk fixture app so the suite can run offline
and without third-party apps; external datasets can supply real native-app
tasks using the same schema. Every task names a verifier kind, a backend
requirement, and the setup needed to reproduce its initial desktop state.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from evals.shared import env_setup

SUITE = "desktop_cua"
DATASET_ENV_VAR = "DESKTOP_CUA_DATA_DIR"
GROUPS = ("observe", "text_form", "navigation", "end_to_end")
VERIFIER_KINDS = ("artifact", "check_state", "window_title")
BACKEND_REQUIREMENTS = ("semantic", "pixel_ok")


@dataclass(frozen=True)
class DesktopTask:
    """One validated desktop CUA task."""

    task_id: str
    group: str
    app: str
    instruction: str
    setup: dict[str, Any] = field(default_factory=dict)
    verifier: dict[str, Any] = field(default_factory=dict)
    timeout_s: float = 300.0
    backend_requirement: str = "semantic"
    notes: str = ""


def semantic_fixture_module(platform: str | None = None) -> str:
    """Choose the native accessibility fixture for the host OS."""
    name = (platform or sys.platform).lower()
    if name.startswith("linux"):
        return "evals.desktop_cua.fixture_gtk"
    if name.startswith("win"):
        return "evals.desktop_cua.fixture_win32"
    if name == "darwin":
        return "evals.desktop_cua.fixture_macos"
    return "evals.desktop_cua.fixture_app"


def _fixture_setup(
    output: str = "{workspace}/note.txt",
    title: str = "Sherry Notes",
    initial: str = "",
    *,
    semantic: bool = False,
) -> dict[str, Any]:
    module = semantic_fixture_module() if semantic else "evals.desktop_cua.fixture_app"
    command = [
        "{python}",
        "-m",
        module,
        "--output",
        output,
        "--title",
        title,
        "--ready-file",
        "{workspace}/ready",
    ]
    if initial:
        command.extend(["--initial", initial])
    return {"launch": command, "seed_files": [], "ready_file": "{workspace}/ready"}


def _artifact_task(
    task_id: str,
    group: str,
    instruction: str,
    *,
    output: str = "{workspace}/note.txt",
    title: str = "Sherry Notes",
    initial: str = "",
    pattern: str = "",
    backend: str = "pixel_ok",
    notes: str = "",
) -> DesktopTask:
    verifier: dict[str, Any] = {"kind": "artifact", "path": output}
    if pattern:
        verifier["pattern"] = pattern
    return DesktopTask(
        task_id=task_id,
        group=group,
        app=title,
        instruction=instruction,
        setup=_fixture_setup(output, title, initial, semantic=backend == "semantic"),
        verifier=verifier,
        backend_requirement=backend,
        notes=notes,
    )


BUILTIN_TASKS: tuple[DesktopTask, ...] = (
    DesktopTask(
        task_id="desktop-observe-apps",
        group="observe",
        app="Sherry Notes",
        instruction="Call list_apps, then list_windows for Sherry Notes, and take a screenshot of the window.",
        setup=_fixture_setup(),
        verifier={
            "kind": "window_title",
            "app": "Sherry Notes",
            "expect": {"title_contains": "Sherry Notes"},
        },
        backend_requirement="pixel_ok",
    ),
    DesktopTask(
        task_id="desktop-observe-state",
        group="observe",
        app="Sherry Notes",
        instruction="Use get_state to read the accessibility tree of Sherry Notes and report one visible element.",
        setup=_fixture_setup(semantic=True),
        verifier={
            "kind": "check_state",
            "app": "Sherry Notes",
            "expect": {"min_elements": 2, "state_contains": ["Sherry Notes"]},
        },
        backend_requirement="semantic",
    ),
    DesktopTask(
        task_id="desktop-observe-screenshot",
        group="observe",
        app="Sherry Notes",
        instruction="Take a screenshot of Sherry Notes, then confirm its window title with list_windows.",
        setup=_fixture_setup(),
        verifier={
            "kind": "window_title",
            "app": "Sherry Notes",
            "expect": {"title_contains": "Sherry Notes"},
        },
        backend_requirement="pixel_ok",
    ),
    DesktopTask(
        task_id="desktop-observe-focus",
        group="observe",
        app="Sherry Notes",
        instruction="Use focus_app on Sherry Notes, then confirm with list_windows that it is still present.",
        setup=_fixture_setup(),
        verifier={
            "kind": "window_title",
            "app": "Sherry Notes",
            "expect": {"title_contains": "Sherry Notes"},
        },
        backend_requirement="pixel_ok",
    ),
    _artifact_task(
        "desktop-type-save",
        "text_form",
        "Focus Sherry Notes, type 'Weekly review ready' into the text area, then press_key Ctrl+S to save.",
        pattern="Weekly review ready",
    ),
    _artifact_task(
        "desktop-type-replace",
        "text_form",
        "Focus Sherry Notes, press Ctrl+A, type 'Second draft', and save with Ctrl+S.",
        initial="First draft\n",
        pattern="Second draft",
    ),
    _artifact_task(
        "desktop-click-save",
        "text_form",
        "Click the Save button in Sherry Notes to save the initial note text.",
        initial="Click saved\n",
        pattern="Click saved",
    ),
    DesktopTask(
        task_id="desktop-form-set",
        group="text_form",
        app="Sherry Form",
        instruction="Use set_value to set the title field to 'Quarterly plan', then confirm with check_state.",
        setup=_fixture_setup(title="Sherry Form", initial="Title\n", semantic=True),
        verifier={
            "kind": "check_state",
            "app": "Sherry Form",
            "expect": {"state_contains": ["Quarterly plan"]},
        },
        backend_requirement="semantic",
    ),
    _artifact_task(
        "desktop-scroll-note",
        "navigation",
        "Focus Sherry Notes, scroll down inside the text area, type 'END', and save with Ctrl+S.",
        initial="line\n" * 60,
        pattern="END",
    ),
    DesktopTask(
        task_id="desktop-drag-window",
        group="navigation",
        app="Sherry Notes",
        instruction="Use drag to move the Sherry Notes window, take a screenshot, and confirm its title.",
        setup=_fixture_setup(),
        verifier={
            "kind": "window_title",
            "app": "Sherry Notes",
            "expect": {"title_contains": "Sherry Notes"},
        },
        backend_requirement="pixel_ok",
    ),
    DesktopTask(
        task_id="desktop-click-nav",
        group="navigation",
        app="Sherry Files",
        instruction="Click the toolbar in Sherry Files and confirm with list_windows that the window remains open.",
        setup=_fixture_setup(title="Sherry Files", semantic=True),
        verifier={
            "kind": "window_title",
            "app": "Sherry Files",
            "expect": {"title_contains": "Sherry Files"},
        },
        backend_requirement="semantic",
    ),
    DesktopTask(
        task_id="desktop-press-key",
        group="navigation",
        app="Sherry Form",
        instruction="Press Tab to move focus to the next field and type 'done' into it.",
        setup=_fixture_setup(title="Sherry Form", semantic=True),
        verifier={
            "kind": "check_state",
            "app": "Sherry Form",
            "expect": {"state_contains": ["done"]},
        },
        backend_requirement="semantic",
    ),
    _artifact_task(
        "desktop-e2e-note",
        "end_to_end",
        "Type 'Action items', press Enter, type '- follow up', then save with Ctrl+S.",
        pattern="- follow up",
    ),
    _artifact_task(
        "desktop-e2e-two-window",
        "end_to_end",
        "Focus Sherry Notes, type 'From window', and save with Ctrl+S.",
        pattern="From window",
    ),
    DesktopTask(
        task_id="desktop-e2e-settings",
        group="end_to_end",
        app="Sherry Settings",
        instruction="Open Sherry Settings, use set_value to set the theme to 'dark', verify with check_state.",
        setup=_fixture_setup(title="Sherry Settings", initial="Theme\n", semantic=True),
        verifier={
            "kind": "check_state",
            "app": "Sherry Settings",
            "expect": {"state_contains": ["dark"]},
        },
        backend_requirement="semantic",
    ),
    _artifact_task(
        "desktop-e2e-form",
        "end_to_end",
        "Focus Sherry Form, fill the title with 'Sprint plan', and save the form.",
        title="Sherry Form",
        pattern="Sprint plan",
        backend="semantic",
    ),
)


def validate_verifier(verifier: dict[str, Any], task_id: str = "") -> dict[str, Any]:
    """Validate and normalize a verifier block (unknown kinds fail closed)."""
    if not isinstance(verifier, dict):
        raise ValueError(f"{task_id}: verifier must be an object")
    kind = str(verifier.get("kind") or "").strip()
    if kind not in VERIFIER_KINDS:
        raise ValueError(f"{task_id}: unknown verifier.kind {kind!r}")
    normalized = dict(verifier)
    normalized["kind"] = kind
    if kind == "artifact":
        if not str(normalized.get("path") or "").strip():
            raise ValueError(f"{task_id}: artifact verifier needs path")
    elif kind == "check_state":
        if not str(normalized.get("app") or "").strip():
            raise ValueError(f"{task_id}: check_state verifier needs app")
        expect = normalized.get("expect")
        if not isinstance(expect, dict) or not any(
            key in expect for key in ("state_contains", "min_elements", "index", "state_target")
        ):
            raise ValueError(f"{task_id}: check_state verifier needs an expect block")
    else:
        if not str(normalized.get("app") or "").strip():
            raise ValueError(f"{task_id}: window_title verifier needs app")
        expect = normalized.get("expect")
        title = (expect or {}).get("title_contains") if isinstance(expect, dict) else ""
        if not str(title or normalized.get("title_contains") or "").strip():
            raise ValueError(f"{task_id}: window_title verifier needs title_contains")
    return normalized


def _task_from(record: dict[str, Any], index: int) -> DesktopTask:
    task_id = str(record.get("task_id") or f"desktop-cua-{index:04d}").strip()
    group = str(record.get("group") or "").strip()
    if group not in GROUPS:
        raise ValueError(f"{task_id}: unknown group {group!r}")
    app = str(record.get("app") or "").strip()
    instruction = str(record.get("instruction") or "").strip()
    if not app or not instruction:
        raise ValueError(f"{task_id}: app and instruction are required")
    backend = str(record.get("backend_requirement") or "semantic").strip()
    if backend not in BACKEND_REQUIREMENTS:
        raise ValueError(f"{task_id}: unknown backend_requirement {backend!r}")
    setup = record.get("setup", {})
    if setup is None:
        setup = {}
    if not isinstance(setup, dict):
        raise ValueError(f"{task_id}: setup must be an object")
    verifier = validate_verifier(record.get("verifier") or {}, task_id)
    timeout_raw = record.get("timeout_s", 300.0)
    try:
        timeout_s = float(timeout_raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{task_id}: invalid timeout_s") from exc
    return DesktopTask(
        task_id=task_id,
        group=group,
        app=app,
        instruction=instruction,
        setup=dict(setup),
        verifier=verifier,
        timeout_s=timeout_s,
        backend_requirement=backend,
        notes=str(record.get("notes") or ""),
    )


def load_dataset(path: Path) -> tuple[DesktopTask, ...]:
    """Parse a JSON/JSONL desktop CUA dataset with unique task ids."""
    records = env_setup.load_json_records(path)
    tasks = tuple(_task_from(record, index) for index, record in enumerate(records))
    ids = [task.task_id for task in tasks]
    duplicates = sorted({task_id for task_id in ids if ids.count(task_id) > 1})
    if duplicates:
        raise ValueError(f"{path}: duplicate task_id(s): {', '.join(duplicates)}")
    return tasks


__all__ = [
    "BACKEND_REQUIREMENTS",
    "BUILTIN_TASKS",
    "DATASET_ENV_VAR",
    "DesktopTask",
    "GROUPS",
    "SUITE",
    "VERIFIER_KINDS",
    "load_dataset",
    "validate_verifier",
]
