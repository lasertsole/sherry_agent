"""Unit tests for real-agent office task verification and reporting."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from evals.saas_workspace import suite as saas_suite
from evals.saas_workspace.real_tasks import (
    BUILTIN_REAL_TASKS,
    ArtifactSpec,
    RealOfficeTask,
    load_real_tasks,
    verify_artifact,
    verify_task_artifacts,
)

pytestmark = [pytest.mark.unit]


def test_builtin_real_task_prompt_and_report_are_separate() -> None:
    task = BUILTIN_REAL_TASKS[0]
    prompt = saas_suite._real_instruction(task)
    assert "quarterly-summary.pdf" in prompt
    assert "skills/builtin/office" in prompt
    report = saas_suite._build_real_report(
        run_id="r1",
        results_dir=Path("/tmp/out"),
        rows=[
            {
                "task_id": task.task_id,
                "passed": True,
                "tokens": {
                    "input": 1000,
                    "output": 100,
                    "cache_read": 500,
                    "cost_usd": 0.01,
                    "cost_basis": "list_price_estimate",
                },
            }
        ],
        dataset_label="builtin",
        duration_s=1.2,
        trace_file=Path("/tmp/out/trace.jsonl"),
    )
    assert report["suite"] == "saas_workspace_real"
    assert report["kind"] == "real agent execution"
    assert report["metrics"]["completion_rate"] == 1.0
    assert report["token_summary"]["total_cost_usd"] == pytest.approx(0.01)


def test_verify_pdf_artifact_requires_header_and_text(tmp_path: Path) -> None:
    spec = ArtifactSpec("report.pdf", ("Quarterly summary 2026", "Revenue 125000"), "pdf")
    missing = verify_artifact(tmp_path, spec)
    assert missing["exists"] is False and missing["passed"] is False

    bad = tmp_path / "report.pdf"
    bad.write_bytes(b"not a pdf Quarterly summary 2026 Revenue 125000")
    assert "header" in str(verify_artifact(tmp_path, spec)["error"])
    assert verify_artifact(tmp_path, spec)["passed"] is False

    good = tmp_path / "good.pdf"
    good.write_bytes(b"%PDF-1.4\n(Quarterly summary 2026)\n(Revenue 125000)\n%%EOF\n")
    result = verify_artifact(tmp_path, ArtifactSpec("good.pdf", spec.contains, "pdf"))
    assert result["passed"] is True and result["missing"] == []


def test_verify_docx_and_rejects_path_escape(tmp_path: Path) -> None:
    with zipfile.ZipFile(tmp_path / "doc.docx", "w") as archive:
        archive.writestr("word/document.xml", "<w:t>Q4 Revenue: 125000</w:t>")
    assert (
        verify_task_artifacts(
            RealOfficeTask(
                "t", "saas", "x", (ArtifactSpec("doc.docx", ("Q4 Revenue: 125000",), "docx"),)
            ),
            tmp_path,
        )["passed"]
        is True
    )
    escaped = verify_artifact(tmp_path, ArtifactSpec("../outside.txt", ("x",)))
    assert escaped["passed"] is False and "escapes" in str(escaped["error"])


def test_load_real_tasks_validates_schema(tmp_path: Path) -> None:
    path = tmp_path / "real.jsonl"
    record = {
        "task_id": "r1",
        "bench": "saas",
        "instruction": "make a pdf",
        "artifacts": [{"path": "a.pdf", "contains": ["Hello"], "format": "pdf"}],
        "timeout_s": 30,
    }
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    tasks = load_real_tasks(path)
    assert tasks[0].task_id == "r1" and tasks[0].artifacts[0].format == "pdf"

    path.write_text(json.dumps({"task_id": "bad", "artifacts": []}), encoding="utf-8")
    with pytest.raises(ValueError, match="no artifact specs"):
        load_real_tasks(path)
    path.write_text(
        json.dumps({"task_id": "bad", "artifacts": [{"contains": ["x"]}]}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="missing path"):
        load_real_tasks(path)
