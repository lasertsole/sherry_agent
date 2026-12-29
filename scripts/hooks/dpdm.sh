#!/usr/bin/env bash
# Circular dependency detection gate for pre-commit.
#
# Entry is a glob over all TS modules, NOT app/app.vue: Nuxt auto-imports
# everything, so app.vue has no explicit imports and dpdm would traverse a
# vacuously empty graph. The glob covers the real .ts import graph; cycles
# routed exclusively through .vue SFC script blocks are out of dpdm's reach.
# --exit-code circular:1 exits non-zero when cycles are found (dpdm >=4
# dropped the old --warning exit semantics).
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../../client"

# Let dpdm expand `app/**/*.{ts,mjs}` itself: passing the expanded file list
# through pre-commit stalls for many minutes, while the glob finishes in ~13s.
# dpdm's own stdout also makes pre-commit's output capture spin indefinitely, so
# buffer it to a log and emit one short line. On failure the full log is printed
# and --exit-code still fails the gate. Clear injected NODE_OPTIONS so shell
# instrumentation cannot slow down the Node walker.
export NODE_OPTIONS=
log=/tmp/dpdm-precommit-hook.log
if ! node ./node_modules/dpdm/lib/bin/dpdm.js 'app/**/*.{ts,mjs}' --circular --exit-code circular:1 --no-progress --no-tree --no-warning > "$log" 2>&1; then
  cat "$log"
  exit 1
fi
echo "dpdm ok"
