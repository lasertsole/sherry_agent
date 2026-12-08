#!/usr/bin/env bash
# Incremental basedpyright gate for pre-push.
#
# pre-commit passes the changed *.py paths as arguments. The script computes
# their reverse-import closure so a changed signature also type-checks its
# callers, which may not be in the pushed diff. If the closure exceeds the cap
# the script prints a hint and emits no paths — locally we skip rather than run
# a near-whole-project analysis; CI still type-checks the full tree.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

affected_file=$(mktemp)
trap 'rm -f "$affected_file"' EXIT

uv run --no-sync python scripts/checks/incremental_typecheck.py "$@" >"$affected_file"

if [[ ! -s "$affected_file" ]]; then
  echo "basedpyright (incremental): no files to check — skipped (see hint above, if any)"
  exit 0
fi

mapfile -t affected <"$affected_file"
echo "basedpyright (incremental): checking ${#affected[@]} affected file(s)"
exec uv run --no-sync basedpyright "${affected[@]}"
