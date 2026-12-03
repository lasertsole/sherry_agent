#!/usr/bin/env bash
# i18n alignment guard for pre-commit: runs the client/ Node check script.
# The script is the CLI for the same core module used by the vitest gate.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../../client"

exec node scripts/check-i18n-align.mjs
