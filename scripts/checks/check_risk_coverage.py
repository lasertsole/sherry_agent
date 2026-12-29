"""Ratchet gate: risk-weighted line coverage may only go up.

Unlike the matrix gates, this gate consumes a ``pytest-cov`` JSON report
(``--coverage-json``) and aggregates its ``files`` entries by the path prefix of
each module in :mod:`risk_registry.json`. Modules carry a tier (P0/P1) and a
weight, so the headline number is a statement-weighted score::

    score = sum(weight * covered) / sum(weight * total)

Three floors keep the score honest: a weighted score that may only drop within
a small noise band, per-tier floors that may never fall, and a P0 module set
that may never shrink. Structural guards require each P0 module to name at
least one perf guard and one recovery/boundary cell (both resolved against the
existing baselines) and at least one core FSM with positive ``pairs`` coverage.

The gate degrades gracefully when no coverage report is supplied: with no
``--coverage-json`` and no ``RISK_COVERAGE_JSON`` it skips the coverage-derived
checks and enforces only the structural/P0-set ratchet. Supplying an explicit
(but missing or malformed) report is always a hard failure.
"""

from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_REGISTRY = REPO_ROOT / "scripts" / "checks" / "risk_registry.json"
DEFAULT_BASELINE = REPO_ROOT / "scripts" / "checks" / "risk_coverage_baseline.json"
DEFAULT_COVERAGE = REPO_ROOT / "coverage.json"
PERF_BASELINE = REPO_ROOT / "scripts" / "checks" / "perf_coverage_baseline.json"
RECOVERY_BASELINE = REPO_ROOT / "scripts" / "checks" / "recovery_coverage_baseline.json"
FSM_BASELINE = REPO_ROOT / "scripts" / "checks" / "fsm_coverage_baseline.json"

SCHEMA = 1
#: A drop of at most this much (0.5 percentage points) is measurement noise.
NOISE = 0.005
#: Absolute floors per tier; only tiers that have registry modules are checked.
TIER_FLOORS = {"P0": 60, "P1": 45, "P2": 35}


def load_registry(path: Path | None = None) -> dict:
    """Load and validate the risk registry.

    @param path Registry JSON path (defaults to ``risk_registry.json``).
    @returns The decoded payload with a ``modules`` object.
    """
    path = Path(path or DEFAULT_REGISTRY)
    payload = json.loads(path.read_text(encoding="utf-8"))
    modules = payload.get("modules")
    if not isinstance(modules, dict) or not modules:
        raise ValueError("risk registry has no modules")
    for name, entry in modules.items():
        if not isinstance(entry, dict):
            raise ValueError(f"risk registry entry {name!r} is not an object")
        if not str(entry.get("path") or ""):
            raise ValueError(f"risk registry entry {name!r} has no path")
        if str(entry.get("tier") or "") not in TIER_FLOORS:
            raise ValueError(f"risk registry entry {name!r} has an unknown tier")
        try:
            float(entry.get("weight") or 0)
        except (TypeError, ValueError):
            raise ValueError(f"risk registry entry {name!r} has an invalid weight")
    return payload


def load_coverage(path: Path) -> dict:
    """Load a ``pytest-cov`` JSON report and expose its ``files`` map.

    @param path Coverage JSON path.
    @returns ``{"files": {<source path>: <file stats>}}``.
    """
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    files = payload.get("files")
    if not isinstance(files, dict):
        raise ValueError(f"coverage JSON {path} has no 'files' object")
    return {"files": files}


def _norm_path(value: str) -> str:
    """Normalise a source path for prefix matching (POSIX separators)."""
    return str(value or "").replace("\\", "/").lstrip("./")


def _file_counts(stats: dict) -> tuple[int, int]:
    """Return ``(covered, total)`` statements from one coverage file entry."""
    summary = stats.get("summary") if isinstance(stats, dict) else None
    if isinstance(summary, dict):
        total = int(summary.get("num_statements") or 0)
        covered = int(summary.get("covered_lines") or 0)
        if total or covered:
            return covered, total
    executed = stats.get("executed_lines") if isinstance(stats, dict) else None
    missing = stats.get("missing_lines") if isinstance(stats, dict) else None
    executed_n = len(executed) if isinstance(executed, list) else 0
    missing_n = len(missing) if isinstance(missing, list) else 0
    return executed_n, executed_n + missing_n


def assign_files(files: dict, registry: dict) -> dict[str, list[tuple[int, int]]]:
    """Map every coverage file to exactly one module by longest path prefix.

    @param files The ``files`` map of a coverage JSON report.
    @param registry Decoded risk registry.
    @returns ``{<module name>: [(covered, total), ...]}`` for matched files.
    """
    prefixes = sorted(
        ((_norm_path(entry.get("path")), name) for name, entry in registry["modules"].items()),
        key=lambda pair: len(pair[0]),
        reverse=True,
    )
    assigned: dict[str, list[tuple[int, int]]] = {name: [] for name in registry["modules"]}
    for raw_path, stats in files.items():
        path = _norm_path(raw_path)
        for prefix, name in prefixes:
            if path == prefix or path.startswith(prefix.rstrip("/") + "/"):
                assigned[name].append(_file_counts(stats))
                break
    return assigned


def compute(coverage: dict | None, registry: dict) -> dict:
    """Compute per-module coverage, the weighted score and per-tier floors.

    @param coverage Output of :func:`load_coverage`, or ``None`` when absent.
    @param registry Decoded risk registry.
    @returns A measurement dict with ``modules``, ``weighted_score``,
        ``tier_coverage``, ``tier_floors`` and ``floor_violations``.
    """
    modules = registry["modules"]
    assigned = assign_files((coverage or {}).get("files") or {}, registry)
    per_module: dict[str, dict] = {}
    for name, counts in assigned.items():
        total = sum(total for _, total in counts)
        covered = sum(covered for covered, _ in counts)
        pct = (covered / total) if total else 0.0
        per_module[name] = {
            "covered": covered,
            "total": total,
            "pct": round(pct, 6),
            "tier": str(modules[name].get("tier") or ""),
            "weight": float(modules[name].get("weight") or 0),
        }

    num = sum(m["weight"] * m["covered"] for m in per_module.values())
    den = sum(m["weight"] * m["total"] for m in per_module.values())
    weighted_score = round(num / den, 6) if den else 0.0

    tiers = sorted({m["tier"] for m in per_module.values()})
    tier_coverage: dict[str, float] = {}
    tier_floors: dict[str, int] = {}
    floor_violations: list[str] = []
    for tier in tiers:
        members = [m for m in per_module.values() if m["tier"] == tier]
        t_num = sum(m["weight"] * m["covered"] for m in members)
        t_den = sum(m["weight"] * m["total"] for m in members)
        t_pct = (t_num / t_den) if t_den else 0.0
        tier_coverage[tier] = round(t_pct, 6)
        # Floors are measured optimistically downward: a tier only gets credit
        # for whole percentage points it has actually covered.
        floor = math.floor(t_pct * 100)
        tier_floors[tier] = int(floor)
        threshold = TIER_FLOORS.get(tier, 0)
        if t_den and floor < threshold:
            floor_violations.append(f"{tier} tier floor {floor}% < {threshold}%")
    return {
        "modules": dict(sorted(per_module.items())),
        "weighted_score": round(weighted_score, 6),
        "tier_coverage": dict(sorted(tier_coverage.items())),
        "tier_floors": dict(sorted(tier_floors.items())),
        "floor_violations": floor_violations,
    }


def _baseline_keys(path: Path, envelope_key: str) -> set[str]:
    """Read the entity names (cases or cells) from a baseline JSON file."""
    if not path.is_file():
        return set()
    payload = json.loads(path.read_text(encoding="utf-8"))
    collection = payload.get(envelope_key) if isinstance(payload, dict) else None
    if not isinstance(collection, dict):
        return set()
    return set(collection)


def _core_fsm_has_pairs(core_names: set[str] | None = None) -> bool:
    """True when at least one core FSM in the baseline has pairs > 0.

    When ``core_names`` is given, only those FSMs count; an empty set means any
    FSM in the baseline qualifies.
    """
    if not FSM_BASELINE.is_file():
        return False
    baseline = json.loads(FSM_BASELINE.read_text(encoding="utf-8"))
    names = core_names if core_names else set(baseline)
    return any(
        int((baseline.get(name) or {}).get("pairs", {}).get("covered") or 0) > 0
        for name in names
        if name in baseline
    )


def structural_violations(
    registry: dict,
    *,
    perf_cases: set[str] | None = None,
    recovery_cells: set[str] | None = None,
    fsm_has_pairs: bool | None = None,
) -> list[str]:
    """Check P0 evidence completeness and the core-FSM pairs guard.

    The check is intentionally loose: a P0 module needs at least one perf case
    that exists in the perf baseline and one recovery cell that exists in the
    recovery baseline. It does not re-run those suites here.
    """
    perf_cases = _baseline_keys(PERF_BASELINE, "cases") if perf_cases is None else perf_cases
    recovery_cells = (
        _baseline_keys(RECOVERY_BASELINE, "cells") if recovery_cells is None else recovery_cells
    )
    core_fsms: set[str] = set()
    failures: list[str] = []
    for name, entry in registry["modules"].items():
        if str(entry.get("tier") or "") != "P0":
            continue
        evidence = entry.get("evidence") or {}
        perf = [str(x) for x in (evidence.get("perf") or [])]
        recovery = [str(x) for x in (evidence.get("recovery") or [])]
        core_fsms.update(str(x) for x in (evidence.get("fsm") or []))
        if not any(case in perf_cases for case in perf):
            failures.append(f"{name}: P0 module has no perf guard in the perf baseline")
        if not any(cell in recovery_cells for cell in recovery):
            failures.append(f"{name}: P0 module has no recovery/boundary cell in the baseline")
    if fsm_has_pairs is None:
        fsm_ok = _core_fsm_has_pairs(core_fsms)
    else:
        fsm_ok = fsm_has_pairs
    if not fsm_ok:
        failures.append("core FSM pairs coverage is zero")
    return failures


def build_baseline(measurement: dict, registry: dict) -> dict:
    """Turn a measurement into the checked-in baseline envelope."""
    return {
        "schema": SCHEMA,
        "weighted_score": measurement["weighted_score"],
        "tier_floors": measurement["tier_floors"],
        "p0_modules": sorted(
            name
            for name, entry in registry["modules"].items()
            if str(entry.get("tier") or "") == "P0"
        ),
        "module_pct": {name: data["pct"] for name, data in measurement["modules"].items()},
    }


def write_baseline(path: Path, baseline: dict) -> None:
    """Persist a baseline as deterministic, pretty JSON."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(baseline, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def read_baseline(path: Path) -> dict:
    """Read and validate a schema-1 risk coverage baseline."""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if payload.get("schema") != SCHEMA:
        raise ValueError("unsupported risk coverage baseline schema")
    for key in ("tier_floors", "p0_modules"):
        if not isinstance(payload.get(key), (dict, list)):
            raise ValueError(f"risk baseline {key} has the wrong type")
    return payload


def compare(
    current: dict,
    baseline: dict,
    registry: dict,
    *,
    coverage_present: bool = True,
    structure: list[str] | None = None,
) -> list[str]:
    """Return human-readable ratchet violations.

    @param current Output of :func:`compute`.
    @param baseline A baseline dict from :func:`read_baseline`.
    @param registry Decoded risk registry.
    @param coverage_present Whether a coverage report was supplied. When false,
        coverage-derived checks are skipped.
    @param structure Precomputed structural violations (computed when None).
    @returns Violations; an empty list means the gate passes.
    """
    failures = list(structure if structure is not None else structural_violations(registry))

    base_p0 = {str(name) for name in (baseline.get("p0_modules") or [])}
    now_p0 = {
        name for name, entry in registry["modules"].items() if str(entry.get("tier") or "") == "P0"
    }
    for name in sorted(base_p0 - now_p0):
        failures.append(f"P0 module set shrank: {name} is no longer P0")

    if not coverage_present:
        return failures

    base_score = float(baseline.get("weighted_score") or 0)
    if current["weighted_score"] + NOISE < base_score:
        failures.append(
            f"weighted score {current['weighted_score']:.4f} < "
            f"baseline {base_score:.4f} (minus {NOISE:.3f} noise)"
        )

    base_floors = baseline.get("tier_floors") or {}
    for tier, before in sorted(base_floors.items()):
        after = int(current["tier_floors"].get(tier, 0))
        if after < int(before):
            failures.append(f"{tier} tier floor {before}% -> {after}%")

    failures.extend(current["floor_violations"])
    return failures


def main(
    argv: list[str] | None = None,
    *,
    registry_path: Path | None = None,
    baseline_path: Path | None = None,
    coverage_json: Path | None = None,
) -> int:
    """Run the risk coverage gate.

    @param argv CLI args (defaults to ``sys.argv[1:]``); ``--update`` rebuilds
        the baseline and ``--coverage-json PATH`` supplies a coverage report.
    @param registry_path Override the risk registry path.
    @param baseline_path Override the baseline JSON path.
    @param coverage_json Override the coverage report path (used by tests).
    @returns Process exit code (0 pass, 1 fail).
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    registry_path = Path(registry_path or DEFAULT_REGISTRY)
    baseline_path = Path(
        baseline_path or os.environ.get("RISK_COVERAGE_BASELINE") or DEFAULT_BASELINE
    )

    cli_coverage: Path | None = None
    if "--coverage-json" in argv:
        idx = argv.index("--coverage-json")
        if idx + 1 >= len(argv):
            print("Risk coverage ratchet FAILED — --coverage-json needs a path", file=sys.stderr)
            return 1
        cli_coverage = Path(argv[idx + 1])

    env_coverage = os.environ.get("RISK_COVERAGE_JSON", "").strip()
    explicit = cli_coverage is not None or bool(env_coverage)
    coverage_path = cli_coverage or (Path(env_coverage) if env_coverage else coverage_json)
    if coverage_path is None and DEFAULT_COVERAGE.is_file():
        coverage_path = DEFAULT_COVERAGE

    try:
        registry = load_registry(registry_path)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Risk coverage ratchet FAILED — bad registry: {exc}", file=sys.stderr)
        return 1

    coverage: dict | None = None
    if coverage_path is not None:
        if not Path(coverage_path).is_file():
            if explicit:
                print(
                    f"Risk coverage ratchet FAILED — coverage JSON not found: {coverage_path}",
                    file=sys.stderr,
                )
                return 1
        else:
            try:
                coverage = load_coverage(Path(coverage_path))
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                print(
                    f"Risk coverage ratchet FAILED — unusable coverage JSON: {exc}",
                    file=sys.stderr,
                )
                return 1

    coverage_present = coverage is not None
    try:
        measurement = compute(coverage, registry)
        structure = structural_violations(registry)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Risk coverage ratchet FAILED — cannot measure: {exc}", file=sys.stderr)
        return 1

    if "--update" in argv:
        try:
            from scripts.checks.ratchet_common import diff_summary, load_any_baseline
        except ModuleNotFoundError:  # direct `python scripts/checks/...` invocation
            from ratchet_common import diff_summary, load_any_baseline

        previous = load_any_baseline(baseline_path)
        new_payload = build_baseline(measurement, registry)
        write_baseline(baseline_path, new_payload)
        print(
            f"Risk coverage ratchet: baseline updated "
            f"({len(registry['modules'])} modules, score {measurement['weighted_score']:.4f}): "
            f"{diff_summary(previous, new_payload)}"
        )
        print(
            "NOTE: a baseline update must land in a reviewed commit whose PR "
            "explains the intentional coverage change; --update is not a CI bypass."
        )
        return 0

    if not baseline_path.is_file():
        print(
            f"Risk coverage ratchet FAILED — baseline missing at {baseline_path}; "
            "initialise it deliberately with --update in a reviewed commit",
            file=sys.stderr,
        )
        return 1

    try:
        baseline = read_baseline(baseline_path)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Risk coverage ratchet FAILED — malformed baseline: {exc}", file=sys.stderr)
        return 1

    failures = compare(
        measurement, baseline, registry, coverage_present=coverage_present, structure=structure
    )
    if failures:
        print("Risk coverage ratchet FAILED — coverage may only increase:", file=sys.stderr)
        for line in failures:
            print(f"  - {line}", file=sys.stderr)
        print(
            "Add tests / evidence or regenerate the baseline deliberately with "
            "python scripts/checks/check_risk_coverage.py --update",
            file=sys.stderr,
        )
        return 1
    print(
        f"Risk coverage ratchet: OK "
        f"({len(registry['modules'])} modules, score {measurement['weighted_score']:.4f})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
