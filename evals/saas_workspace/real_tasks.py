"""Real-agent office tasks for the SaaS/workspace suite (separate from fixtures).

The offline ``fixtures.py`` tasks remain deterministic verifier-outcome fixtures.
These tasks drive the real main agent in a throwaway workspace and verify the
artifacts it produced, so the report never mixes fixture scores with real runs.
"""

from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ArtifactSpec:
    """One expected deliverable and the text substrings it must contain."""

    path: str
    contains: tuple[str, ...]
    format: str = "text"


@dataclass(frozen=True)
class RealOfficeTask:
    """One real-agent office task with artifact verification."""

    task_id: str
    bench: str
    instruction: str
    artifacts: tuple[ArtifactSpec, ...]
    timeout_s: float = 240.0


BUILTIN_REAL_TASKS: tuple[RealOfficeTask, ...] = (
    RealOfficeTask(
        task_id="office-quarterly-pdf",
        bench="saas",
        instruction=(
            "Create a valid PDF report at `quarterly-summary.pdf` in the project "
            "directory. It must contain the exact heading `Quarterly summary 2026` "
            "and the line `Revenue 125000`. Use the built-in office pdf skill "
            "scripts when convenient, verify the file's contents, and do not ask "
            "questions."
        ),
        artifacts=(
            ArtifactSpec(
                path="quarterly-summary.pdf",
                contains=("Quarterly summary 2026", "Revenue 125000"),
                format="pdf",
            ),
        ),
        timeout_s=180.0,
    ),
)


def _read_artifact_text(path: Path, fmt: str) -> str:
    if fmt == "pdf":
        return path.read_bytes().decode("latin-1", "replace")
    if fmt == "docx":
        with zipfile.ZipFile(path) as archive:
            return archive.read("word/document.xml").decode("utf-8", "replace")
    if fmt == "xlsx":
        with zipfile.ZipFile(path) as archive:
            return archive.read("xl/worksheets/sheet1.xml").decode("utf-8", "replace")
    if fmt == "pptx":
        with zipfile.ZipFile(path) as archive:
            return "\n".join(
                archive.read(name).decode("utf-8", "replace")
                for name in sorted(archive.namelist())
                if name.startswith("ppt/slides/slide") and name.endswith(".xml")
            )
    return path.read_text(encoding="utf-8", errors="replace")


def verify_artifact(workspace: Path, spec: ArtifactSpec) -> dict[str, object]:
    """Check one expected artifact; never raises for malformed deliverables."""
    target = (workspace / spec.path).resolve()
    workspace_root = workspace.resolve()
    row: dict[str, object] = {
        "path": spec.path,
        "format": spec.format,
        "exists": False,
        "contains": [],
        "missing": list(spec.contains),
        "passed": False,
        "error": "",
    }
    try:
        target.relative_to(workspace_root)
    except ValueError:
        row["error"] = "artifact path escapes workspace"
        return row
    if not target.is_file():
        return row
    row["exists"] = True
    try:
        if spec.format == "pdf" and not target.read_bytes().startswith(b"%PDF"):
            row["error"] = "missing %PDF header"
            return row
        text = _read_artifact_text(target, spec.format)
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        row["error"] = f"{type(exc).__name__}: {exc}"
        return row
    found = [needle for needle in spec.contains if needle in text]
    missing = [needle for needle in spec.contains if needle not in text]
    row["contains"] = found
    row["missing"] = missing
    row["passed"] = not missing and not row["error"]
    return row


def verify_task_artifacts(task: RealOfficeTask, workspace: Path) -> dict[str, object]:
    """Verify every expected artifact for one task."""
    artifacts = [verify_artifact(workspace, spec) for spec in task.artifacts]
    passed = bool(artifacts) and all(bool(item["passed"]) for item in artifacts)
    return {"passed": passed, "artifacts": artifacts}


def _spec_from(record: dict) -> ArtifactSpec:
    path = str(record.get("path") or "").strip()
    if not path:
        raise ValueError("artifact spec is missing path")
    contains = record.get("contains") or []
    if isinstance(contains, str):
        contains = [contains]
    return ArtifactSpec(
        path=path,
        contains=tuple(str(item) for item in contains if str(item).strip()),
        format=str(record.get("format") or "text"),
    )


def _task_from(record: dict, index: int) -> RealOfficeTask:
    task_id = str(record.get("task_id") or f"office-real-{index:04d}").strip()
    artifacts = record.get("artifacts") or []
    if not isinstance(artifacts, list) or not artifacts:
        raise ValueError(f"{task_id}: real task has no artifact specs")
    return RealOfficeTask(
        task_id=task_id,
        bench=str(record.get("bench") or "saas").strip(),
        instruction=str(record.get("instruction") or "").strip(),
        artifacts=tuple(_spec_from(dict(item)) for item in artifacts if isinstance(item, dict)),
        timeout_s=float(record.get("timeout_s") or 240.0),
    )


def load_real_tasks(path: Path) -> tuple[RealOfficeTask, ...]:
    """Parse a JSON array/wrapper or JSONL real-office task dataset."""
    text = path.read_text(encoding="utf-8-sig")
    try:
        payload: object = json.loads(text)
    except ValueError:
        records = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        if isinstance(payload, dict):
            wrapped = payload.get("tasks") or payload.get("data") or payload.get("cases")
            records = wrapped if isinstance(wrapped, list) else [payload]
        elif isinstance(payload, list):
            records = payload
        else:
            raise ValueError("dataset must be a JSON array/wrapper or JSONL")
    if not isinstance(records, list) or not records:
        raise ValueError("dataset has no real office tasks")
    return tuple(_task_from(dict(record), index) for index, record in enumerate(records))


__all__ = [
    "BUILTIN_REAL_TASKS",
    "ArtifactSpec",
    "RealOfficeTask",
    "load_real_tasks",
    "verify_artifact",
    "verify_task_artifacts",
]
