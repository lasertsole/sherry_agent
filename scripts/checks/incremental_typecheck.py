"""Select files for incremental type checking via the reverse import graph.

A per-file basedpyright run only reports the files in the push. That misses the
most dangerous case: changing a function signature in a core module while its
callers (which were not pushed) keep passing the old arguments. This script
starts from the changed files, walks the import graph *backwards* (who imports
them, directly or transitively), and prints the resulting file list for the
pre-push hook to feed to basedpyright.

The graph is grimp's (the same one import-linter builds) via ``find_downstream_modules``
— note that grimp's ``find_descendants`` means "submodules in the package tree",
NOT "modules that import this one".
"""

from __future__ import annotations

import argparse
import sys
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from grimp import ImportGraph, build_graph

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CAP = 200
_CACHE_DIR = ".import_linter_cache"  # shared with the import-linter hook


@dataclass(frozen=True)
class AffectedResult:
    """Outcome of the reverse-closure computation.

    `files` is empty when the closure exceeds `cap`: in that case the check is
    deliberately degraded to a hint (see `report`) instead of running a
    near-whole-project analysis locally.
    """

    files: tuple[Path, ...]
    capped: bool
    cap: int
    total: int
    warnings: tuple[str, ...]

    def report(self, stream: TextIO) -> None:
        """Emit warnings and the cap-degradation hint to `stream` (stderr in the CLI)."""
        for warning in self.warnings:
            print(f"[incremental_typecheck] warning: {warning}", file=stream)
        if self.capped:
            print(
                f"[incremental_typecheck] affected closure has {self.total} files "
                f"(cap {self.cap}); skipping basedpyright locally — CI type-checks "
                f"the full tree.",
                file=stream,
            )


def _load_root_packages(repo_root: Path) -> tuple[str, ...]:
    """Read `[tool.importlinter].root_packages` so the graph matches the CI gate."""
    with (repo_root / "pyproject.toml").open("rb") as fh:
        config = tomllib.load(fh)
    packages = tuple(config["tool"]["importlinter"]["root_packages"])
    if not packages:
        msg = "no [tool.importlinter].root_packages configured in pyproject.toml"
        raise ValueError(msg)
    return packages


def build_import_graph(repo_root: Path = REPO_ROOT) -> ImportGraph:
    """Build grimp's import graph over the same root packages import-linter uses."""
    # grimp locates root packages through importlib (sys.path). When this file
    # is run by path, sys.path[0] is scripts/checks/, not the repo root.
    root = str(repo_root.resolve())
    if root not in sys.path:
        sys.path.insert(0, root)
    return build_graph(
        *_load_root_packages(repo_root),
        cache_dir=str(repo_root / _CACHE_DIR),
    )


def _relative_file(path: str | Path, repo_root: Path) -> Path | None:
    """Normalize a changed path to a repo-relative path, or None if outside the repo."""
    candidate = Path(path)
    try:
        resolved = (candidate if candidate.is_absolute() else repo_root / candidate).resolve()
        return resolved.relative_to(repo_root)
    except (ValueError, OSError):
        return None


def _file_to_module(rel: Path) -> str | None:
    """Map a repo-relative ``foo/bar.py`` to the dotted module ``foo.bar``."""
    if rel.suffix != ".py":
        return None
    parts = list(rel.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts) or None


def _module_to_files(module: str, repo_root: Path) -> list[Path]:
    """Map a dotted module name back to the source file(s) that define it."""
    rel = Path(*module.split("."))
    candidates = (rel.with_suffix(".py"), rel / "__init__.py")
    return [candidate for candidate in candidates if (repo_root / candidate).is_file()]


def _is_package(module: str, repo_root: Path) -> bool:
    """Whether a module refers to a package (has an ``__init__.py``)."""
    return (repo_root / Path(*module.split(".")) / "__init__.py").is_file()


def affected_files(
    changed_files: Iterable[str | Path],
    *,
    graph: ImportGraph | None = None,
    repo_root: Path = REPO_ROOT,
    cap: int = DEFAULT_CAP,
) -> AffectedResult:
    """Return changed files plus their transitive reverse-import closure.

    A changed ``foo/core.py`` finds every module that imports ``foo.core``
    (directly or through intermediaries). A changed ``foo/__init__.py`` also
    includes importers of any descendant, because the package's public surface
    itself changed.

    `graph` is injectable so callers (and tests) can avoid rescanning the tree;
    when omitted it is built from the project's import-linter root packages.
    """
    root = repo_root.resolve()
    changed: set[Path] = set()
    modules: set[str] = set()
    warnings: list[str] = []

    for raw in changed_files:
        rel = _relative_file(raw, root)
        if rel is None:
            warnings.append(f"path outside repository, skipped: {raw}")
            continue
        if not (root / rel).is_file():
            warnings.append(f"file does not exist, skipped: {rel.as_posix()}")
            continue
        if rel.suffix != ".py":
            continue
        changed.add(rel)
        module = _file_to_module(rel)
        if module is None:
            warnings.append(f"no module name for file, skipped: {rel.as_posix()}")
        else:
            modules.add(module)

    # Nothing to check (e.g. a docs-only push) — avoid building the whole graph.
    if not modules:
        return AffectedResult(tuple(sorted(changed)), False, cap, len(changed), tuple(warnings))

    if graph is None:
        graph = build_import_graph(root)

    downstream: set[str] = set()
    known_modules = graph.modules
    for module in sorted(modules):
        if module not in known_modules:
            warnings.append(f"module not in import graph: {module}")
            continue
        # For __init__.py the changed unit is the whole package: as_package=True
        # returns importers outside the package, including those that import a
        # descendant (re-exported through __init__).
        downstream.update(
            graph.find_downstream_modules(module, as_package=_is_package(module, root))
        )

    files = set(changed)
    for module in downstream:
        files.update(_module_to_files(module, root))

    total = len(files)
    if total > cap:
        return AffectedResult((), True, cap, total, tuple(warnings))
    return AffectedResult(tuple(sorted(files)), False, cap, total, tuple(warnings))


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry: print affected file paths (one per line) on stdout."""
    parser = argparse.ArgumentParser(
        description="Select changed Python files plus their reverse-import callers."
    )
    parser.add_argument("changed_files", nargs="*", type=Path, help="changed .py file paths")
    parser.add_argument("--cap", type=int, default=DEFAULT_CAP, help="max files to check")
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="repository root (defaults to this script's project root)",
    )
    args = parser.parse_args(argv)

    result = affected_files(args.changed_files, cap=args.cap, repo_root=args.repo_root)
    result.report(sys.stderr)
    for path in result.files:
        print(path.as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
