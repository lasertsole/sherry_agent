#!/usr/bin/env bash
# Lightweight whole-repo static gates, aggregated into ONE pre-push hook.
#
# These seven checks are fast (~2s each) and pure local information (no network,
# no full coverage run). Running them here gives the developer feedback BEFORE
# the push instead of waiting for the CI hygiene/docs jobs. CI keeps running
# all of them as the authoritative merge gate — this hook is only an early
# warning, never a replacement.
#
# Aggregated in one script so pre-commit spawns one process, not seven, and the
# developer sees every failure in one pass (fail-slow, report-all). Keep this
# list in sync with ci.yml's `version`, `hygiene` and `docs-gate` jobs and with
# scripts/check_verify_parity.py.
set -uo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

failures=0
run_check() {
  local label="$1"
  shift
  printf '[pre-push] %s ... ' "$label"
  if "$@" >/dev/null 2>&1; then
    printf 'OK\n'
  else
    printf 'FAILED\n' >&2
    printf '  -> %s\n' "$*" >&2
    failures=$((failures + 1))
  fi
}

run_check "version consistency" node scripts/version.mjs check
run_check "verify/CI parity" uv run --no-sync python scripts/check_verify_parity.py
run_check "repo boundaries" uv run --no-sync python scripts/checks/check_repo_boundaries.py
run_check "docs parity (4 languages)" uv run --no-sync python scripts/check_docs_parity.py
run_check "markdown links" uv run --no-sync python scripts/check_doc_links.py
run_check "doc language labels" uv run --no-sync python scripts/check_doc_language.py
run_check "structure debt ratchet" uv run --no-sync python scripts/checks/check_structure_debt.py

if [ "$failures" -gt 0 ]; then
  printf '\n[pre-push] %d static gate(s) failed — fix before pushing (CI runs the same checks).\n' \
    "$failures" >&2
  exit 1
fi
