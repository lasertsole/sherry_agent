#!/usr/bin/env bash
# i18n alignment guard for pre-commit: runs the client/ Node check script.
#
# By default only the fast, always-green checks run (locale key parity + SFC
# <i18n> block language coverage). Set I18N_STRICT=1 to additionally require
# every static t()/tm()/safeT()/'$t()' key to resolve in a locale or inline block.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../../client"

args=()
if [[ "${I18N_STRICT:-0}" == "1" ]]; then
  args+=(--strict)
fi

exec node scripts/check-i18n-align.mjs "${args[@]}"
