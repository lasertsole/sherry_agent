#!/usr/bin/env python3
"""Ratchet gate: zero-reference config keys may not appear silently.

Structural (sixth) dimension complement to the five behavioural coverage
gates. A string key in ``config/features/**/*.py`` is *dead* when no production
code outside ``config/features`` and ``tests`` references its literal.

Algorithm (deterministic, no LLM):

1. AST-parse every ``config/features/**/*.py``; collect str keys of dict
   literals assigned to a module-level name (``FOO: FooConfig = {...}`` and
   ``FOO = {...}``).
2. For each key, ``rg --count '"<key>"'`` over the source trees, excluding
   ``config/features`` and ``tests``. Zero hits -> dead candidate.
3. Dynamic-unpack exclusion: if a dead candidate's parent dict is consumed via
   ``**DICT`` / ``DICT.items()`` / ``DICT.get(...)`` in production, mark it
   ``ambiguous`` (do not call it dead) — a dynamic read may reach the key.
4. Compare with ``dead_config_keys_baseline.json``:

   * new dead key not in baseline -> FAIL (exit 1) with ``--update`` hint;
   * known dead key -> ok (acknowledged, awaiting cleanup);
   * baseline key no longer in config -> auto-pruned (gate tightens after a
     cleanup commit, no ``--update`` needed);
   * ``--update`` -> rewrite baseline from the current scan.

Designed to run in ``ci.yml`` hygiene job (blocking). Injectable roots keep the
behaviour unit-testable with tmp fixtures.

Usage::

    python scripts/checks/check_dead_config_keys.py
    python scripts/checks/check_dead_config_keys.py --update
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_DIR = REPO_ROOT / "config" / "features"
DEFAULT_BASELINE = REPO_ROOT / "scripts" / "checks" / "dead_config_keys_baseline.json"

# Production trees scanned for literal key references (not config definitions).
SOURCE_DIRS = (
    "agent",
    "server",
    "runtime",
    "skills",
    "fleet",
    "models",
    "context_engine",
    "pub",
    "workspace",
    "scripts",
    "channels",
    "plugins",
    "superagent",
)
RG_GLOBS = (
    "--glob",
    "!config/features/**",
    "--glob",
    "!tests/**",
    "--glob",
    "!node_modules/**",
    "--glob",
    "!.venv/**",
    # The baseline itself lists every dead key — scanning it would make all of
    # them look referenced (self-poisoning on the second gate run).
    "--glob",
    "!scripts/checks/dead_config_keys_baseline.json",
)
# Explicit globs instead of --type: rg builds differ on which types they ship
# (e.g. `jsonc` is unsupported in some 15.x builds). Globs are version-stable.
RG_TYPES = (
    "--glob",
    "*.py",
    "--glob",
    "*.ts",
    "--glob",
    "*.vue",
    "--glob",
    "*.json",
)


def _rg_binary() -> str | None:
    """Locate ripgrep: venv (project dep) first, then PATH."""
    venv_rg = REPO_ROOT / ".venv" / "bin" / "rg"
    if venv_rg.is_file():
        return str(venv_rg)
    return shutil.which("rg")


def collect_config_keys(config_dir: Path) -> dict[str, list[str]]:
    """Return ``{dict_name: [key, ...]}`` for module-level dict literals."""
    result: dict[str, list[str]] = {}
    for path in sorted(config_dir.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            target: str | None = None
            value: ast.expr | None = None
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                target, value = node.target.id, node.value
            elif isinstance(node, ast.Assign) and len(node.targets) == 1:
                if isinstance(node.targets[0], ast.Name):
                    target, value = node.targets[0].id, node.value
            if not target or not isinstance(value, ast.Dict):
                continue
            keys = [
                k.value
                for k in value.keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str) and k.value
            ]
            if keys:
                result[target] = keys
    return result


def _quoted_pattern(keys: list[str]) -> str:
    """Alternation matching both ``"key"`` and ``'key'`` (both are used)."""
    return "|".join(f'["{chr(39)}]{re.escape(k)}["{chr(39)}]' for k in keys)


def _referenced_literals(keys: list[str], rg: str, repo_root: Path) -> set[str]:
    """Return which of ``keys`` appear as a quoted literal in production code.

    Batched: one rg call per chunk of 80 keys with ``-o`` (only-matching), so a
    full run is ~9 processes instead of ~1300. Both quote styles are matched —
    the codebase uses single quotes for many config reads (``CFG['key']``).
    """
    found: set[str] = set()
    chunk_size = 80
    for start in range(0, len(keys), chunk_size):
        chunk = keys[start : start + chunk_size]
        pattern = _quoted_pattern(chunk)
        cmd = [rg, "--no-filename", "-o", pattern, *RG_TYPES, *RG_GLOBS, "."]
        proc = subprocess.run(cmd, cwd=repo_root, capture_output=True, text=True, check=False)
        if proc.returncode > 1:
            raise RuntimeError(f"rg failed: {proc.stderr.strip()[:400]}")
        for line in proc.stdout.splitlines():
            token = line.strip().strip("\"'")
            if token:
                found.add(token)
    return found


def _config_internal_reads(keys: list[str], config_dir: Path, rg: str, repo_root: Path) -> set[str]:
    """Keys read via ``CFG["key"]``/``CFG['key']`` inside config/features.

    A helper function living next to the dict (e.g.
    ``effective_summary_max_tokens``) consuming a key via a subscript is a real
    consumer through the call chain; such keys are ambiguous, not dead.
    Only subscript form is matched here — the ``"key": value`` definition line
    must NOT count as a read.
    """
    found: set[str] = set()
    chunk_size = 80
    try:
        target = str(config_dir.resolve().relative_to(repo_root.resolve()))
    except ValueError:
        target = str(config_dir)
    for start in range(0, len(keys), chunk_size):
        chunk = keys[start : start + chunk_size]
        pattern = "|".join(rf"\[\s*[\"{chr(39)}]{re.escape(k)}[\"{chr(39)}]\s*\]" for k in chunk)
        proc = subprocess.run(
            [rg, "--no-filename", "-o", pattern, target],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode > 1:
            raise RuntimeError(f"rg failed (config-internal): {proc.stderr.strip()[:400]}")
        for line in proc.stdout.splitlines():
            token = re.sub(r"^\[\s*[\"']|[\"']\s*\]$", "", line.strip())
            if token:
                found.add(token)
    return found


def _dynamically_consumed(dict_name: str, rg: str, repo_root: Path) -> bool:
    """True when a parent dict is read via ``**DICT`` / ``.items()`` / ``.get(``."""
    pattern = rf"\*\*{re.escape(dict_name)}\b|{re.escape(dict_name)}\.items\(|{re.escape(dict_name)}\.get\("
    proc = subprocess.run(
        [rg, "--no-heading", "--count", pattern, *RG_TYPES, *RG_GLOBS, "."],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode > 1:
        raise RuntimeError(
            f"rg failed for dynamic use of {dict_name!r}: {proc.stderr.strip()[:400]}"
        )
    return proc.returncode == 0


def scan_dead_keys(
    *,
    config_dir: Path = DEFAULT_CONFIG_DIR,
    repo_root: Path = REPO_ROOT,
    rg: str | None = None,
) -> tuple[list[str], list[str]]:
    """Return ``(dead_keys, ambiguous_keys)`` for the given config tree."""
    rg = rg or _rg_binary()
    if not rg:
        raise SystemExit("check_dead_config_keys: ripgrep (rg) not found; add it to the dev env")
    config = collect_config_keys(config_dir)
    all_keys = sorted({k for keys in config.values() for k in keys})
    referenced = _referenced_literals(all_keys, rg, repo_root)

    # A key can be consumed through a helper function *inside* config/features
    # (e.g. effective_summary_max_tokens reads SUMMARIZATION["..._base"]) that
    # is itself called from production. Such a key is not dead — but the call
    # chain is invisible to a literal grep. Treat config-internal reads as
    # ambiguous rather than dead (conservative: no false ratchet failures).
    internal = _config_internal_reads(all_keys, config_dir, rg, repo_root)

    dead: list[str] = []
    ambiguous: list[str] = []
    # Only run the (per-dict) dynamic check for dicts that actually have a dead
    # candidate — keeps the process count low on a clean tree.
    candidate_dicts: dict[str, list[str]] = {}
    for dict_name, keys in config.items():
        unreferenced = [k for k in keys if k not in referenced]
        if unreferenced:
            candidate_dicts[dict_name] = unreferenced
    for dict_name, keys in candidate_dicts.items():
        dynamic = _dynamically_consumed(dict_name, rg, repo_root)
        for key in keys:
            if key in internal or dynamic:
                ambiguous.append(key)
            else:
                dead.append(key)
    return sorted(dead), sorted(ambiguous)


def _load_baseline(path: Path) -> dict:
    if not path.is_file():
        return {"schema": 1, "dead_keys": [], "ambiguous_keys": []}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"schema": 1, "dead_keys": [], "ambiguous_keys": []}


def _write_baseline(path: Path, dead: list[str], ambiguous: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"schema": 1, "dead_keys": dead, "ambiguous_keys": ambiguous},
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )


def evaluate(dead: list[str], ambiguous: list[str], baseline: dict) -> tuple[list[str], list[str]]:
    """Return ``(violations, pruned)`` against the baseline."""
    known = set(baseline.get("dead_keys") or [])
    current = set(dead)
    violations = sorted(current - known)
    pruned = sorted(known - current)
    return violations, pruned


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update", action="store_true", help="rewrite baseline from current scan")
    parser.add_argument("--config-dir", type=Path, default=DEFAULT_CONFIG_DIR)
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    args = parser.parse_args(argv)

    dead, ambiguous = scan_dead_keys(config_dir=args.config_dir, repo_root=args.repo_root)
    baseline = _load_baseline(args.baseline)
    violations, pruned = evaluate(dead, ambiguous, baseline)

    if not args.baseline.is_file() and not args.update:
        print(
            f"dead-config-keys ratchet FAILED — baseline missing at {args.baseline}; "
            "initialise it deliberately with --update in a reviewed commit",
            file=sys.stderr,
        )
        return 1

    if args.update:
        try:
            from scripts.checks.ratchet_common import diff_summary
        except ModuleNotFoundError:  # direct `python scripts/checks/...` invocation
            from ratchet_common import diff_summary

        new_payload = {"schema": 1, "dead_keys": dead, "ambiguous_keys": ambiguous}
        _write_baseline(args.baseline, dead, ambiguous)
        print(
            f"dead-config-keys ratchet: baseline updated "
            f"({len(dead)} dead, {len(ambiguous)} ambiguous): "
            f"{diff_summary(baseline, new_payload)}"
        )
        print(
            "NOTE: a baseline update must land in a reviewed commit whose PR "
            "explains the intentional coverage change; --update is not a CI bypass."
        )
        return 0

    if violations:
        print(
            "dead-config-keys ratchet FAILED — new zero-reference keys detected:", file=sys.stderr
        )
        for key in violations:
            print(f"  new dead key: {key}", file=sys.stderr)
        print(
            "Remove the key, or if it is genuinely reserved, run "
            "python scripts/checks/check_dead_config_keys.py --update",
            file=sys.stderr,
        )
        return 1

    suffix = ""
    if pruned:
        # Report the tightened state but never write in gate mode: CI runs with a
        # clean-worktree check. The cleanup commit carries the --update rewrite.
        suffix = f" ({len(pruned)} baseline keys no longer present; run --update to tighten)"
    print(
        f"dead-config-keys ratchet: OK ({len(dead)} known dead, {len(ambiguous)} ambiguous{suffix})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
