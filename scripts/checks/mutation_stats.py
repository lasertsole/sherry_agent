"""Normalize mutmut 3 results into the per-module mutation baseline shape.

Two inputs are supported:

* ``--input stats.json`` — an already-normalized payload, or a mutmut
  ``export-cicd-stats`` JSON. The latter is global, so callers pass one file per
  module job and combine them with ``--module``.
* ``--mutants-dir mutants`` — read mutmut 3's ``<path>.meta`` files directly and
  aggregate exit codes per module root from ``mutation_module_map.json``.

The output is always ``{"schema": 1, "modules": {...}}`` with
``score = killed / (killed + survived + timeout + suspicious)``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
MODULE_MAP = REPO_ROOT / "scripts" / "checks" / "mutation_module_map.json"
COUNT_KEYS = ("killed", "survived", "timeout", "suspicious")
EXIT_STATUS = {
    None: "not_checked",
    0: "survived",
    1: "killed",
    3: "killed",
    5: "no_tests",
    33: "no_tests",
    34: "skipped",
    36: "timeout",
    24: "timeout",
    -24: "timeout",
    152: "timeout",
    255: "timeout",
}


def normalize_modules(raw: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Turn raw per-module counts into the stable baseline shape."""
    modules: dict[str, dict[str, Any]] = {}
    for name, values in raw.items():
        counts = {key: int(values.get(key, 0) or 0) for key in COUNT_KEYS}
        denominator = sum(counts.values())
        score = counts["killed"] / denominator if denominator else 0.0
        modules[name] = {**counts, "score": round(score, 4)}
    return modules


def payload(modules: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Wrap normalized modules with the schema marker."""
    return {"schema": 1, "modules": dict(sorted(modules.items()))}


def _module_for_path(path: str, module_map: dict[str, list[str]]) -> str | None:
    """Return the mapped module root for a mutated source path."""
    normalized = path.replace("\\", "/").lstrip("./")
    for module in module_map:
        key = module.strip("/")
        if normalized == key or normalized.startswith(key + "/"):
            return key
    return None


def from_mutants_dir(
    mutants_dir: Path, module_map: dict[str, list[str]]
) -> dict[str, dict[str, int]]:
    """Aggregate mutmut 3 meta files per mapped module."""
    totals: dict[str, dict[str, int]] = {}
    for meta in sorted(Path(mutants_dir).rglob("*.meta")):
        source = str(meta.relative_to(mutants_dir))[: -len(".meta")]
        module = _module_for_path(source, module_map)
        if module is None:
            continue
        data = json.loads(meta.read_text(encoding="utf-8"))
        bucket = totals.setdefault(module, {key: 0 for key in COUNT_KEYS})
        for exit_code in data.get("exit_code_by_key", {}).values():
            status = EXIT_STATUS.get(exit_code, "suspicious")
            if status in bucket:
                bucket[status] += 1
            elif status == "suspicious":
                bucket["suspicious"] += 1
    return totals


def from_stats_file(path: Path, module: str | None) -> dict[str, dict[str, int]]:
    """Read a normalized or mutmut CI/CD stats JSON file."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if "modules" in data:
        return {
            name: {key: int(values.get(key, 0) or 0) for key in COUNT_KEYS}
            for name, values in data["modules"].items()
        }
    if module is None:
        raise ValueError("--module is required for a global mutmut CI/CD stats file")
    return {module: {key: int(data.get(key, 0) or 0) for key in COUNT_KEYS}}


def main(argv: list[str] | None = None) -> int:
    """Write normalized mutation stats to stdout or ``--output``."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path)
    parser.add_argument("--module")
    parser.add_argument("--mutants-dir", type=Path, default=Path("mutants"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)

    module_map = json.loads(MODULE_MAP.read_text(encoding="utf-8"))
    if args.input is not None:
        raw = from_stats_file(args.input, args.module)
    else:
        raw = from_mutants_dir(args.mutants_dir, module_map)
    text = json.dumps(payload(normalize_modules(raw)), indent=2, sort_keys=True) + "\n"
    if args.output is not None:
        Path(args.output).write_text(text, encoding="utf-8")
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
