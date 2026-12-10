"""Generate a SKILL.md skeleton from a user description (skill creation wizard).

The auxiliary LLM is best-effort: when no model is configured or the call
fails, a deterministic skeleton is used so the wizard still produces a valid,
editable starting point. The generated skill always lands in an ``auto`` tree —
the main agent's or one expert's private tree.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from loguru import logger

from config import AUTO_SKILLS_DIR, expert_auto_skills_dir, validate_expert_id

__all__ = ["SkillScaffoldError", "scaffold_skill"]

_SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")

_SYSTEM_PROMPT = """You are a skill skeleton generator. Write ONE complete SKILL.md file for the user's description.

Requirements:
1. Start with YAML frontmatter containing exactly: name (kebab-case), description (one line), scope (all/main_only/subagent_only).
2. Body sections in this order: ## Overview, ## Use Cases, ## Caveats, ## Example.
3. Give 3-5 bullets under Use Cases and 2-3 bullets under Caveats.
4. The Example section is one short usage example, not code that implements the skill.
5. Do not add other sections, commentary, markdown fences, or file paths.
6. Write the whole file in English.
"""

_FALLBACK = """---
name: {name}
description: {description}
scope: all
---

## Overview

{name} is for: **{description}**. The content below is a starting point; fill in the steps, commands and verification for the actual task.

## Use Cases

- The user explicitly asks for a task related to "{description}".
- The same kind of steps keep recurring and are worth turning into a reusable workflow.
- The existing workflow has caveats that are easy to miss.

## Caveats

- Confirm the input and goal before running steps with side effects.
- Re-read the result to verify afterwards; do not rely on the exit code alone.
- If the description conflicts with the actual situation, follow the user's current request.

## Example

The user provides a "{description}" task → follow the steps in this skill and report the verification result at the end.
"""


class SkillScaffoldError(ValueError):
    """The wizard request could not produce a valid skill."""


def _infer_name(description: str) -> str:
    ascii_words = re.findall(r"[a-z0-9]+", description.lower())
    name = "-".join(ascii_words)[:48].strip("-")
    if not name or name[0].isdigit():
        name = f"skill-{name}" if name else "new-skill"
    return name


def _strip_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return cleaned


def _normalize_frontmatter(content: str, name: str, description: str) -> str:
    """Force the requested name/scope so a model cannot write outside the dir."""
    body = content
    if body.startswith("---"):
        parts = body.split("---", 2)
        if len(parts) == 3:
            body = parts[2].lstrip("\n")
    return f"---\nname: {name}\ndescription: {description}\nscope: all\n---\n\n{body.strip()}\n"


async def _generate_with_llm(name: str, description: str, llm: Any) -> str | None:
    try:
        from langchain_core.messages import HumanMessage, SystemMessage

        response = await llm.ainvoke(
            [
                SystemMessage(content=_SYSTEM_PROMPT),
                HumanMessage(content=f"name: {name}\ndescription: {description}"),
            ]
        )
        text = _strip_fences(str(getattr(response, "content", response) or ""))
        if text and "## Overview" in text:
            return _normalize_frontmatter(text, name, description)
    except Exception as exc:  # noqa: BLE001 - the wizard must degrade, not 500
        logger.warning("skill scaffold LLM unavailable, using template: {}", exc)
    return None


def _target_root(expert_id: str | None) -> Path:
    return expert_auto_skills_dir(expert_id) if expert_id else AUTO_SKILLS_DIR


async def scaffold_skill(
    description: str,
    name: str | None = None,
    expert_id: str | None = None,
    *,
    llm: Any = "auto",
) -> dict[str, Any]:
    """Create a skeleton skill and return its name, path and SKILL.md text."""
    clean_description = str(description or "").strip()
    if not clean_description:
        raise SkillScaffoldError("description is required")
    clean_name = str(name or "").strip() or _infer_name(clean_description)
    if not _SKILL_NAME_RE.match(clean_name):
        raise SkillScaffoldError(
            "name must start with a lowercase letter/digit and use only letters, digits, ._-"
        )
    clean_expert = str(expert_id or "").strip() or None
    if clean_expert:
        clean_expert = validate_expert_id(clean_expert)

    content = None
    if llm == "off":
        pass  # explicit deterministic mode (tests / offline use)
    elif llm is not None and llm != "auto":
        content = await _generate_with_llm(clean_name, clean_description, llm)
    else:
        try:
            from models.LLMs import build_auxiliary_llm

            content = await _generate_with_llm(
                clean_name, clean_description, build_auxiliary_llm(temperature=0, thinking=False)
            )
        except Exception as exc:  # noqa: BLE001 - no model configured is normal locally
            logger.debug("skill scaffold auxiliary LLM unavailable: {}", exc)
    if content is None:
        content = _FALLBACK.format(name=clean_name, description=clean_description)

    target = _target_root(clean_expert) / clean_name
    if target.exists():
        raise SkillScaffoldError(f"skill '{clean_name}' already exists")
    target.mkdir(parents=True, exist_ok=True)
    (target / "SKILL.md").write_text(content, encoding="utf-8")
    (target / "references").mkdir(exist_ok=True)
    (target / "references" / "README.md").write_text(
        "# References\n\nAdd supporting documents for this skill here.\n", encoding="utf-8"
    )
    (target / "scripts").mkdir(exist_ok=True)
    (target / "scripts" / "README.md").write_text(
        "# Scripts\n\nAdd helper scripts for this skill here.\n", encoding="utf-8"
    )
    return {
        "name": clean_name,
        "path": str(target),
        "skill_md": content,
        "expert_id": clean_expert,
    }
