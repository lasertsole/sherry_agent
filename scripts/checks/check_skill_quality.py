#!/usr/bin/env python3
"""Static quality gate for builtin/auto skill packages.

Checks frontmatter trigger token budgets, duplicate names, local markdown links,
companion references, obvious mid-sentence truncation, and active usage records
that no longer point at a skill directory.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pub.func.estimate_tokens import estimate_text_tokens  # noqa: E402
from skills.loader import parse_frontmatter  # noqa: E402

TRIGGER_BUDGET = 50
_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
_AUTO_REF_RE = re.compile(r"`((?:references|scripts)/[A-Za-z0-9_.\-/]+)`")
_DANGLING_TAIL = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "in",
        "is",
        "of",
        "on",
        "or",
        "per",
        "the",
        "to",
        "with",
    }
)


def _skill_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for category in ("builtin", "auto"):
        base = root / "skills" / category
        if base.is_dir():
            files.extend(
                p
                for p in base.rglob("SKILL.md")
                if not any(part.startswith(".") for part in p.relative_to(root).parts)
            )
    return sorted(files)


def check_root(root: Path = ROOT) -> list[str]:
    """Return human-readable violations for *root* (empty when clean)."""
    errors: list[str] = []
    files = _skill_files(root)
    names: dict[str, Path] = {}
    for path in files:
        content = path.read_text(encoding="utf-8")
        meta: dict[str, Any] = parse_frontmatter(content)
        name = str(meta.get("name") or "").strip()
        if not name:
            errors.append(f"{path.relative_to(root)}: missing skill name")
        elif name in names:
            errors.append(f"{path.relative_to(root)}: duplicate skill name {name!r}")
        else:
            names[name] = path
        for field in ("description", "when_to_use", "when_not_to_use"):
            if not str(meta.get(field) or "").strip():
                errors.append(f"{path.relative_to(root)}: missing {field}")
        for field in ("when_to_use", "when_not_to_use"):
            value = str(meta.get(field) or "").strip()
            if value and estimate_text_tokens(value) > TRIGGER_BUDGET:
                errors.append(f"{path.relative_to(root)}: {field} exceeds {TRIGGER_BUDGET} tokens")
        prose = re.sub(r"```.*?```", "", content, flags=re.DOTALL)
        prose = re.sub(r"`[^`\n]*`", "", prose)
        for match in _LINK_RE.finditer(prose):
            target = match.group(1).strip().split()[0].strip("<>")
            if not target or target.startswith(("#", "http://", "https://", "mailto:")):
                continue
            target = target.split("#", 1)[0]
            if target and target != "..." and not (path.parent / target).exists():
                errors.append(f"{path.relative_to(root)}: dead link {target}")
        if path.parts[-4:-2] == ("skills", "auto") or "/auto/" in path.as_posix():
            for match in _AUTO_REF_RE.finditer(content):
                target = match.group(1)
                if not (path.parent / target).exists():
                    errors.append(f"{path.relative_to(root)}: missing companion {target}")
    # Truncation check applies to auto skill markdown (curator/split regressions).
    auto_root = root / "skills" / "auto"
    if auto_root.is_dir():
        for path in sorted(auto_root.rglob("*.md")):
            if any(part.startswith(".") for part in path.relative_to(root).parts):
                continue
            text = path.read_text(encoding="utf-8").rstrip()
            if not text:
                errors.append(f"{path.relative_to(root)}: empty markdown")
                continue
            last_line = next(
                (line.strip() for line in reversed(text.splitlines()) if line.strip()), ""
            )
            last_word = re.sub(r"[^A-Za-z0-9_\-]", "", last_line.split()[-1].lower())
            if last_line and last_line[-1] not in ".,;:!?)`'\"-":
                if last_word in _DANGLING_TAIL:
                    errors.append(
                        f"{path.relative_to(root)}: looks truncated at {last_line[-60:]!r}"
                    )
    # Usage accounting: active records must resolve to a known skill/alias.
    usage_path = root / "skills" / "auto" / ".usage.json"
    if usage_path.is_file():
        try:
            usage = json.loads(usage_path.read_text(encoding="utf-8"))
        except ValueError as exc:
            errors.append(f"skills/auto/.usage.json: invalid JSON: {exc}")
            usage = {}
        known = set(names)
        for base in (
            root / "skills" / "builtin",
            root / "skills" / "auto",
            root / "skills" / ".archive",
        ):
            if base.is_dir():
                known |= {
                    p.name for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")
                }
        for name, record in usage.items():
            if isinstance(record, dict) and record.get("state", "active") == "active":
                if name not in known:
                    errors.append(
                        f"skills/auto/.usage.json: active record has no skill dir: {name}"
                    )
    for usage_file in sorted((root / "skills" / "auto" / ".usage").glob("*.json")):
        try:
            record = json.loads(usage_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append(f"{usage_file.relative_to(root)}: unreadable: {exc}")
            continue
        if isinstance(record, dict) and record.get("state", "active") == "active":
            name = str(record.get("name") or usage_file.stem)
            if not (root / "skills" / "auto" / name).is_dir():
                errors.append(
                    f"{usage_file.relative_to(root)}: active record has no skill dir: {name}"
                )
    return errors


def main(argv: list[str] | None = None) -> int:
    """Run the skill quality gate; optional argv[0] overrides the repo root."""
    args = list(sys.argv[1:] if argv is None else argv)
    root = Path(args[0]).resolve() if args else ROOT
    errors = check_root(root)
    if errors:
        print("Skill quality gate FAILED:", file=sys.stderr)
        for error in errors:
            print(f"  {error}", file=sys.stderr)
        return 1
    print(f"Skill quality gate: OK ({len(_skill_files(root))} skills)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
