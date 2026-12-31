"""Tests for the built-in office skills and the static skill quality gate."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.checks import check_skill_quality
from skills.loader import scan_skills

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

REPO_ROOT = Path(__file__).resolve().parents[2]
OFFICE = REPO_ROOT / "skills" / "builtin" / "office"


def test_office_skills_discovered_and_scripts_have_help() -> None:
    names = {skill["name"] for skill in scan_skills(use_cache=False)}
    assert {"docx", "xlsx", "pptx", "pdf"} <= names
    for skill in ("docx", "xlsx", "pptx", "pdf"):
        skill_dir = OFFICE / skill
        assert (skill_dir / "SKILL.md").is_file()
        for script in sorted((skill_dir / "scripts").glob("*.py")):
            completed = subprocess.run(
                [sys.executable, str(script), "--help"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            assert completed.returncode == 0, f"{script}: {completed.stderr}"


def test_stdlib_office_scripts_create_and_read_artifacts(tmp_path: Path) -> None:
    docx = tmp_path / "report.docx"
    xlsx = tmp_path / "sheet.xlsx"
    pdf = tmp_path / "report.pdf"
    commands = [
        [
            sys.executable,
            str(OFFICE / "docx/scripts/create_docx.py"),
            "--output",
            str(docx),
            "--title",
            "Quarterly report",
            "--paragraph",
            "Summary ready",
        ],
        [
            sys.executable,
            str(OFFICE / "xlsx/scripts/create_xlsx.py"),
            "--output",
            str(xlsx),
            "--row",
            "A1=Item",
            "--row",
            "B1=42",
        ],
        [
            sys.executable,
            str(OFFICE / "pdf/scripts/create_pdf.py"),
            "--output",
            str(pdf),
            "--title",
            "Quarterly summary 2026",
            "--line",
            "Revenue 125000",
        ],
    ]
    for command in commands:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=30, check=False)
        assert completed.returncode == 0, completed.stderr
    reads = [
        [
            sys.executable,
            str(OFFICE / "docx/scripts/read_docx.py"),
            str(docx),
            "--contains",
            "Summary ready",
        ],
        [
            sys.executable,
            str(OFFICE / "xlsx/scripts/read_xlsx.py"),
            str(xlsx),
            "--contains",
            "B1=42",
        ],
        [
            sys.executable,
            str(OFFICE / "pdf/scripts/extract_pdf_text.py"),
            str(pdf),
            "--contains",
            "Revenue 125000",
        ],
    ]
    for command in reads:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=30, check=False)
        assert completed.returncode == 0, completed.stderr
    if shutil.which("soffice") or shutil.which("libreoffice"):
        pptx = tmp_path / "deck.pptx"
        created = subprocess.run(
            [
                sys.executable,
                str(OFFICE / "pptx/scripts/create_pptx.py"),
                "--output",
                str(pptx),
                "--title",
                "Plan",
                "--bullet",
                "Ship it",
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert created.returncode == 0, created.stderr or created.stdout
        read = subprocess.run(
            [
                sys.executable,
                str(OFFICE / "pptx/scripts/read_pptx.py"),
                str(pptx),
                "--contains",
                "Ship it",
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert read.returncode == 0, read.stderr


def test_skill_quality_gate_passes_repository_tree() -> None:
    assert check_skill_quality.check_root(REPO_ROOT) == []
    assert check_skill_quality.main([str(REPO_ROOT)]) == 0


def test_skill_quality_gate_flags_missing_companion_truncation_and_usage(tmp_path: Path) -> None:
    auto = tmp_path / "skills" / "auto"
    bad = auto / "bad-skill"
    bad.mkdir(parents=True)
    (bad / "SKILL.md").write_text(
        "---\n"
        "name: bad-skill\n"
        "description: desk\n"
        "when_to_use: use it\n"
        "when_not_to_use: never\n"
        "---\n"
        "Read `references/missing.md` and [gone](gone.md).\n"
        "The value is\n",
        encoding="utf-8",
    )
    (auto / ".usage.json").write_text(json.dumps({"ghost": {"state": "active"}}), encoding="utf-8")
    errors = check_skill_quality.check_root(tmp_path)
    joined = "\n".join(errors)
    assert "missing companion references/missing.md" in joined
    assert "dead link gone.md" in joined
    assert "looks truncated" in joined
    assert "active record has no skill dir: ghost" in joined


def test_verified_change_skill_companions_are_complete() -> None:
    skill = REPO_ROOT / "skills" / "auto" / "verified-change-execution"
    if not skill.is_dir():
        pytest.skip("skills/auto is local runtime state (gitignored), not present in CI")
    text = (skill / "SKILL.md").read_text(encoding="utf-8")
    for name in (
        "part01.md",
        "part02.md",
        "dependency-pin-upgrade.md",
        "recoverable-file-cleanup.md",
        "test-coverage-hardening.md",
    ):
        assert (skill / "references" / name).is_file()
    assert "part02.md" in text
    part02 = (skill / "references" / "part02.md").read_text(encoding="utf-8").rstrip()
    assert "per-layer" in part02
    assert "Verification of this skill's output" in part02
    for script in (
        "batch-absence-check.sh",
        "trash-protocol-check.sh",
        "protected-object-check.sh",
        "tests-only-delta.sh",
    ):
        assert (skill / "scripts" / script).is_file()
