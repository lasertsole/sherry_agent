"""Append TaskFlow evidence-chain and boundary context to a child task.

The handoff JSON requirement itself lives in the child system prompt so every
spawn produces one. This module only injects the step-specific contract a free
form child cannot know: the expected causal evidence chain and the files it may
modify.
"""

from __future__ import annotations

from typing import Any


def prepend_evidence_chain(
    task: str,
    expected_evidence_chain: list[dict] | None,
    allowed_paths: list[str] | None,
) -> str:
    """Return ``task`` with the step's expected evidence contract appended."""
    chain = [node for node in (expected_evidence_chain or []) if isinstance(node, dict)]
    if not chain and not allowed_paths:
        return task

    lines: list[str] = ["", "## Expected Evidence Chain"]
    lines.append("Produce evidence for each node below, in dependency order.")
    lines.append("")
    for index, node in enumerate(chain, 1):
        node_id = str(node.get("id") or "")
        node_type = str(node.get("type") or "")
        target = str(node.get("target") or "")
        description = str(node.get("description") or "")
        expected_output = str(node.get("expected_output") or "")
        depends_on = str(node.get("depends_on") or "")
        label = f"[{node_id}] " if node_id else ""
        lines.append(f"{index}. {label}{description or target}")
        if node_type:
            lines.append(f"   type: {node_type}")
        if target:
            lines.append(f"   target: {target}")
        if expected_output:
            lines.append(f"   expected output: {expected_output}")
        if depends_on:
            lines.append(f"   depends on: {depends_on} (complete this first)")
        lines.append("")

    if allowed_paths:
        lines.append("## Modification Boundary")
        lines.append("You may ONLY modify these files/directories:")
        for path in allowed_paths:
            lines.append(f"  - {path}")
        lines.append("Any modification outside this boundary will be flagged.")
        lines.append("")

    return task + "\n".join(lines)


def evidence_chain_from_step(
    step: dict[str, Any] | None,
) -> tuple[list[dict] | None, list[str] | None]:
    """Extract the two evidence fields from a TaskFlow step dict."""
    if not step:
        return None, None
    chain = [node for node in (step.get("expected_evidence_chain") or []) if isinstance(node, dict)]
    allowed = [str(path).strip() for path in (step.get("allowed_paths") or []) if str(path).strip()]
    return chain or None, allowed or None
