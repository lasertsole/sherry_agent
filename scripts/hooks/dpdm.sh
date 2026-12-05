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
# Keep stdout tiny — pre-commit's output capture chokes on dpdm's full dep tree
# and warning list. Circular dependencies are still printed and still fail the
# gate via --exit-code. Clear injected NODE_OPTIONS so WorkBuddy's shell
# instrumentation cannot slow down the Node walker.
export NODE_OPTIONS=
exec pnpm exec dpdm 'app/**/*.{ts,mjs}' --circular --exit-code circular:1 --no-progress --no-tree --no-warning
