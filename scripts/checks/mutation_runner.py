"""mutmut runner: pick the narrowest test set for the active mutant.

mutmut 3 exposes the active mutant through ``MUTANT_UNDER_TEST`` as a mangled
name such as ``agent.tools.taskflow.config.x_build__mutmut_3``. The prefix maps
to one of the module roots in ``mutation_module_map.json``; the runner invokes
only that module's tests. Unknown or missing mutant ids fall back to every
mapped test path so a format change in mutmut cannot silently skip testing.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def _repo_root() -> Path:
    """Resolve the real checkout even when mutmut executes a copied runner."""
    path = Path(__file__).resolve()
    for parent in path.parents:
        if parent.name == "mutants":
            return parent.parent
    return path.parents[2]


REPO_ROOT = _repo_root()
MODULE_MAP = REPO_ROOT / "scripts" / "checks" / "mutation_module_map.json"


def _module_prefix(mutant: str) -> str:
    """Return the dotted/path prefix before the mutmut name suffix."""
    return mutant.partition("__mutmut_")[0]


def select_test_paths(mutant: str, module_map: dict[str, list[str]]) -> list[str]:
    """Return the test paths for the module owning *mutant*."""
    prefix = _module_prefix(mutant)
    dotted = prefix.replace("/", ".")
    for module, paths in module_map.items():
        dotted_module = module.strip("/").replace("/", ".")
        if prefix.startswith(module) or dotted.startswith(dotted_module):
            return paths
    return [path for paths in module_map.values() for path in paths]


def main(argv: list[str] | None = None) -> int:
    """Run pytest for the active mutant and return its exit code."""
    extra = list(sys.argv[1:] if argv is None else argv)
    module_map = json.loads(MODULE_MAP.read_text(encoding="utf-8"))
    paths = select_test_paths(os.environ.get("MUTANT_UNDER_TEST", ""), module_map)
    cmd = [sys.executable, "-m", "pytest", "-x", "-q", *paths, *extra]
    return subprocess.run(cmd, cwd=REPO_ROOT, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
