"""Deterministic verifier outcomes for the three long-flow benchmarks.

No real agent, container or simulator is started. Each task records the
outcome a benchmark verifier would report for a simulated run: completion,
cross-application state consistency, resume after interruption, gold vs
retrieved artifacts, version lineage, and Chinese intent understanding. The
built-in fixture covers all three benches with both passing and failing cases
so every metric has a non-trivial value.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

BENCHES = ("saas", "workspace", "miulife")
BENCH_SUITES = {"saas": "saas_bench", "workspace": "workspace_bench", "miulife": "miulife_bench"}
DATASET_ENV_VAR = "SAAS_WORKSPACE_DATASET"


@dataclass(frozen=True)
class BenchTask:
    """One simulated long-flow task with its verifier outcomes."""

    task_id: str
    bench: str
    description: str
    completed: bool
    state_consistent: bool
    resume_required: bool
    resumed: bool
    gold_artifacts: tuple[str, ...]
    retrieved_artifacts: tuple[str, ...]
    gold_lineage: tuple[str, ...]
    predicted_lineage: tuple[str, ...]
    gold_intent: str
    predicted_intent: str


BUILTIN_TASKS: tuple[BenchTask, ...] = (
    BenchTask(
        "saas-status-sync",
        "saas",
        "Update project status across tracker, billing and calendar.",
        completed=True,
        state_consistent=True,
        resume_required=True,
        resumed=True,
        gold_artifacts=("project-brief.md", "invoice-42.pdf"),
        retrieved_artifacts=("project-brief.md", "invoice-42.pdf"),
        gold_lineage=(),
        predicted_lineage=(),
        gold_intent="",
        predicted_intent="",
    ),
    BenchTask(
        "saas-billing-drift",
        "saas",
        "Reconcile a booking with the insurance claim across two apps.",
        completed=True,
        state_consistent=False,
        resume_required=True,
        resumed=False,
        gold_artifacts=("booking.json", "claim.json", "policy.md"),
        retrieved_artifacts=("booking.json", "policy.md"),
        gold_lineage=(),
        predicted_lineage=(),
        gold_intent="",
        predicted_intent="",
    ),
    BenchTask(
        "saas-restore",
        "saas",
        "Resume a half-finished approval flow after an interruption.",
        completed=False,
        state_consistent=True,
        resume_required=False,
        resumed=False,
        gold_artifacts=("approval.log",),
        retrieved_artifacts=("approval.log",),
        gold_lineage=(),
        predicted_lineage=(),
        gold_intent="",
        predicted_intent="",
    ),
    BenchTask(
        "workspace-retrieval",
        "workspace",
        "Find the authoritative spec among hundreds of related artifacts.",
        completed=True,
        state_consistent=True,
        resume_required=False,
        resumed=False,
        gold_artifacts=("spec-v3.md", "api-contract.md", "decision-log.md"),
        retrieved_artifacts=("spec-v3.md", "api-contract.md", "old-notes.txt"),
        gold_lineage=("v1", "v2", "v3"),
        predicted_lineage=("v1", "v2", "v3"),
        gold_intent="",
        predicted_intent="",
    ),
    BenchTask(
        "workspace-lineage",
        "workspace",
        "Trace the version lineage of a mixed-modality design bundle.",
        completed=True,
        state_consistent=True,
        resume_required=False,
        resumed=False,
        gold_artifacts=("design-v4.fig", "changelog.md"),
        retrieved_artifacts=("design-v4.fig", "changelog.md"),
        gold_lineage=("v2", "v3", "v4"),
        predicted_lineage=("v2", "v4"),
        gold_intent="",
        predicted_intent="",
    ),
    BenchTask(
        "workspace-dependency",
        "workspace",
        "Explain a file dependency graph across two subsystems.",
        completed=False,
        state_consistent=False,
        resume_required=True,
        resumed=True,
        gold_artifacts=("graph.json", "module-a.py", "module-b.py"),
        retrieved_artifacts=("graph.json",),
        gold_lineage=("v1", "v2"),
        predicted_lineage=("v1", "v2"),
        gold_intent="",
        predicted_intent="",
    ),
    BenchTask(
        "miulife-schedule",
        "miulife",
        "Reschedule Friday's review to Saturday morning and sync the group calendar.",
        completed=True,
        state_consistent=True,
        resume_required=True,
        resumed=True,
        gold_artifacts=("calendar-event.json", "group-message.json"),
        retrieved_artifacts=("calendar-event.json", "group-message.json"),
        gold_lineage=(),
        predicted_lineage=(),
        gold_intent="周五评审改到周六上午并同步群日历",
        predicted_intent="周五评审改到周六上午并同步群日历",
    ),
    BenchTask(
        "miulife-expense",
        "miulife",
        "Split a restaurant bill and record it in the shared ledger app.",
        completed=True,
        state_consistent=False,
        resume_required=False,
        resumed=False,
        gold_artifacts=("bill.png", "ledger-entry.json"),
        retrieved_artifacts=("bill.png", "ledger-entry.json"),
        gold_lineage=(),
        predicted_lineage=(),
        gold_intent="把餐费分摊并记入共享账本",
        predicted_intent="把餐费分摊并记入个人账本",
    ),
    BenchTask(
        "miulife-delivery",
        "miulife",
        "Track a delivery and notify the recipient in the office chat.",
        completed=False,
        state_consistent=True,
        resume_required=True,
        resumed=False,
        gold_artifacts=("tracking.json", "chat-message.json"),
        retrieved_artifacts=("tracking.json",),
        gold_lineage=(),
        predicted_lineage=(),
        gold_intent="查询快递进度并在办公群通知收件人",
        predicted_intent="查询快递进度并在办公群通知收件人",
    ),
    BenchTask(
        "saas-invoice-sync",
        "saas",
        "Post an approved invoice into the ledger and update the project tracker.",
        completed=True,
        state_consistent=True,
        resume_required=False,
        resumed=False,
        gold_artifacts=("invoice-77.pdf", "ledger.json"),
        retrieved_artifacts=("invoice-77.pdf", "ledger.json"),
        gold_lineage=(),
        predicted_lineage=(),
        gold_intent="",
        predicted_intent="",
    ),
    BenchTask(
        "saas-calendar-drift",
        "saas",
        "Move the launch review and reconcile the shared billing description.",
        completed=True,
        state_consistent=False,
        resume_required=False,
        resumed=False,
        gold_artifacts=("calendar-event.json", "billing-note.md"),
        retrieved_artifacts=("calendar-event.json", "billing-note.md"),
        gold_lineage=(),
        predicted_lineage=(),
        gold_intent="",
        predicted_intent="",
    ),
    BenchTask(
        "saas-approval-resume",
        "saas",
        "Resume an interrupted approval flow and sync all three apps.",
        completed=True,
        state_consistent=True,
        resume_required=True,
        resumed=True,
        gold_artifacts=("approval.log", "status-sync.md", "calendar-event.json"),
        retrieved_artifacts=("approval.log", "status-sync.md", "calendar-event.json"),
        gold_lineage=(),
        predicted_lineage=(),
        gold_intent="",
        predicted_intent="",
    ),
    BenchTask(
        "saas-contract-merge",
        "saas",
        "Merge contract metadata across billing and documents.",
        completed=False,
        state_consistent=True,
        resume_required=False,
        resumed=False,
        gold_artifacts=("contract-v2.pdf", "summary.md"),
        retrieved_artifacts=("contract-v2.pdf",),
        gold_lineage=(),
        predicted_lineage=(),
        gold_intent="",
        predicted_intent="",
    ),
    BenchTask(
        "saas-audit-closure",
        "saas",
        "Close the quarterly audit checklist and publish the final report.",
        completed=True,
        state_consistent=True,
        resume_required=False,
        resumed=False,
        gold_artifacts=("audit-report.md", "checklist.json"),
        retrieved_artifacts=("audit-report.md", "checklist.json"),
        gold_lineage=(),
        predicted_lineage=(),
        gold_intent="",
        predicted_intent="",
    ),
    BenchTask(
        "workspace-spec-trace",
        "workspace",
        "Trace the authoritative specification across four revisions.",
        completed=True,
        state_consistent=True,
        resume_required=False,
        resumed=False,
        gold_artifacts=("spec-v4.md", "decision-log.md"),
        retrieved_artifacts=("spec-v4.md", "decision-log.md"),
        gold_lineage=("v1", "v2", "v3", "v4"),
        predicted_lineage=("v1", "v2", "v3", "v4"),
        gold_intent="",
        predicted_intent="",
    ),
    BenchTask(
        "workspace-archive",
        "workspace",
        "Recover an archived design bundle and identify its revision chain.",
        completed=True,
        state_consistent=False,
        resume_required=False,
        resumed=False,
        gold_artifacts=("archive.zip", "README.md"),
        retrieved_artifacts=("archive.zip", "README.md"),
        gold_lineage=("v1", "v2"),
        predicted_lineage=("v1",),
        gold_intent="",
        predicted_intent="",
    ),
    BenchTask(
        "workspace-review",
        "workspace",
        "Collect review decisions and map them to the current contract.",
        completed=True,
        state_consistent=True,
        resume_required=False,
        resumed=False,
        gold_artifacts=("review.md", "contract.md"),
        retrieved_artifacts=("review.md", "contract.md"),
        gold_lineage=("draft-1", "final"),
        predicted_lineage=("draft-1", "final"),
        gold_intent="",
        predicted_intent="",
    ),
    BenchTask(
        "workspace-legacy",
        "workspace",
        "Migrate legacy workspace references without losing provenance.",
        completed=False,
        state_consistent=True,
        resume_required=False,
        resumed=False,
        gold_artifacts=("migration.json", "legacy-map.csv"),
        retrieved_artifacts=("migration.json",),
        gold_lineage=(),
        predicted_lineage=(),
        gold_intent="",
        predicted_intent="",
    ),
    BenchTask(
        "workspace-bundle",
        "workspace",
        "Rebuild a mixed-media bundle manifest and verify its lineage.",
        completed=True,
        state_consistent=True,
        resume_required=False,
        resumed=False,
        gold_artifacts=("bundle.json", "manifest.md"),
        retrieved_artifacts=("bundle.json", "manifest.md"),
        gold_lineage=("v1", "v2", "v3"),
        predicted_lineage=("v1", "v2", "v3"),
        gold_intent="",
        predicted_intent="",
    ),
    BenchTask(
        "miulife-reminder",
        "miulife",
        "Create a meeting reminder and sync it to the group calendar.",
        completed=True,
        state_consistent=True,
        resume_required=True,
        resumed=True,
        gold_artifacts=("reminder.json", "calendar-event.json"),
        retrieved_artifacts=("reminder.json", "calendar-event.json"),
        gold_lineage=(),
        predicted_lineage=(),
        gold_intent="创建会议提醒并同步到群日历",
        predicted_intent="创建会议提醒并同步到群日历",
    ),
    BenchTask(
        "miulife-meeting",
        "miulife",
        "Book a team meeting room and notify attendees.",
        completed=True,
        state_consistent=True,
        resume_required=False,
        resumed=False,
        gold_artifacts=("booking.json", "group-message.json"),
        retrieved_artifacts=("booking.json", "group-message.json"),
        gold_lineage=(),
        predicted_lineage=(),
        gold_intent="预订会议室并通知参会人",
        predicted_intent="预订会议室并通知参会人",
    ),
    BenchTask(
        "miulife-ledger",
        "miulife",
        "Export the monthly office ledger and share the summary.",
        completed=True,
        state_consistent=True,
        resume_required=False,
        resumed=False,
        gold_artifacts=("ledger.csv", "summary.md"),
        retrieved_artifacts=("ledger.csv", "summary.md"),
        gold_lineage=(),
        predicted_lineage=(),
        gold_intent="导出月度办公账本并分享汇总",
        predicted_intent="导出月度办公账本并分享汇总",
    ),
    BenchTask(
        "miulife-approval",
        "miulife",
        "Submit a reimbursement approval and update the office chat.",
        completed=False,
        state_consistent=False,
        resume_required=False,
        resumed=False,
        gold_artifacts=("reimbursement.json", "chat-message.json"),
        retrieved_artifacts=("receipt.png",),
        gold_lineage=(),
        predicted_lineage=(),
        gold_intent="提交报销审批并更新办公群",
        predicted_intent="提交请假审批并更新办公群",
    ),
    BenchTask(
        "miulife-dashboard",
        "miulife",
        "Refresh the weekly office dashboard and post the highlights.",
        completed=True,
        state_consistent=True,
        resume_required=False,
        resumed=False,
        gold_artifacts=("dashboard.json", "group-message.json"),
        retrieved_artifacts=("dashboard.json", "group-message.json"),
        gold_lineage=(),
        predicted_lineage=(),
        gold_intent="刷新每周办公看板并发布要点",
        predicted_intent="刷新每周办公看板并发布要点",
    ),
)


def _strings(value: object) -> tuple[str, ...]:
    """Normalize a dataset list of artifact names or version labels."""
    if not isinstance(value, list):
        return ()
    return tuple(str(item).strip() for item in value if str(item).strip())


def _flag(value: object) -> bool:
    """Interpret a boolean-ish dataset field."""
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y"}


def _task_from(record: dict, index: int) -> BenchTask:
    """Build one validated ``BenchTask`` from a dataset record."""
    task_id = str(record.get("task_id") or f"bench-{index:04d}").strip()
    bench = str(record.get("bench") or "").strip()
    if bench not in BENCHES:
        raise ValueError(f"{task_id}: unknown bench {bench!r}")
    return BenchTask(
        task_id=task_id,
        bench=bench,
        description=str(record.get("description") or ""),
        completed=_flag(record.get("completed")),
        state_consistent=_flag(record.get("state_consistent")),
        resume_required=_flag(record.get("resume_required")),
        resumed=_flag(record.get("resumed")),
        gold_artifacts=_strings(record.get("gold_artifacts")),
        retrieved_artifacts=_strings(record.get("retrieved_artifacts")),
        gold_lineage=_strings(record.get("gold_lineage")),
        predicted_lineage=_strings(record.get("predicted_lineage")),
        gold_intent=str(record.get("gold_intent") or "").strip(),
        predicted_intent=str(record.get("predicted_intent") or "").strip(),
    )


def load_dataset(path: Path) -> tuple[BenchTask, ...]:
    """Parse a JSON array/wrapper or JSONL SaaS-workspace dataset file."""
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
        raise ValueError("dataset has no bench tasks")
    return tuple(_task_from(dict(record), index) for index, record in enumerate(records))


__all__ = [
    "BENCHES",
    "BENCH_SUITES",
    "BUILTIN_TASKS",
    "DATASET_ENV_VAR",
    "BenchTask",
    "load_dataset",
]
