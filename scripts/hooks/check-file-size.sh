#!/usr/bin/env bash
# Pre-commit line-size gate.
#
# NEW files must stay under their language threshold; an EXISTING file over the
# threshold only warns (the grandfather rule — the three split plans drive their
# burn-down, this hook only stops the next 2,000-line file from appearing).
#
# Thresholds: .py 1000, .vue 500, .ts 500. Tests, vendored code, eval fixtures
# and locale data are excluded.
#
# Without arguments the staged index is checked (pre-commit). CI passes
# `--base <sha>` or FILE_SIZE_BASE to compare that commit range instead.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

base="${FILE_SIZE_BASE:-}"
while [ "$#" -gt 0 ]; do
  case "$1" in
    --base)
      if [ "$#" -lt 2 ]; then
        echo "ERROR: --base requires a commit" >&2
        exit 2
      fi
      base="$2"
      shift 2
      ;;
    --base=*)
      base="${1#--base=}"
      shift
      ;;
    *)
      echo "ERROR: unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

if [ -n "$base" ]; then
  if ! git rev-parse --verify "${base}^{commit}" >/dev/null 2>&1; then
    echo "file size limit: base commit '$base' not found - skipped"
    exit 0
  fi
  if git merge-base "$base" HEAD >/dev/null 2>&1; then
    diff_args=("$base...HEAD")
  else
    diff_args=("$base" "HEAD")
  fi
  status_table=$(git diff --name-status "${diff_args[@]}")
  changed_files=$(git diff --name-only --diff-filter=ACMR "${diff_args[@]}")
else
  status_table=$(git diff --cached --name-status)
  changed_files=$(git diff --cached --name-only --diff-filter=ACMR)
fi

py_max=1000
vue_max=500
ts_max=500

is_excluded() {
  case "$1" in
    skills/builtin/* | vendor/* | evals/* | tests/*) return 0 ;;
    */__tests__/* | *client/app/i18n/locales/*) return 0 ;;
    *.test.* | *.integration.test.*) return 0 ;;
    *) return 1 ;;
  esac
}

errors=0
warnings=0

while IFS= read -r file; do
  [ -n "$file" ] || continue
  case "$file" in
    *.py) max=$py_max ;;
    *.vue) max=$vue_max ;;
    *.ts) max=$ts_max ;;
    *) continue ;;
  esac
  is_excluded "$file" && continue
  # A staged path may already be gone (or a mode-only change).
  [ -f "$file" ] || continue

  # Count logical lines (a file without a trailing newline must not lose one).
  lines=$(awk 'END { print NR }' "$file")
  [ "$lines" -gt "$max" ] || continue

  # A git mv is recorded as R (rename) in the full index, but a path-limited
  # diff (or --diff-filter=A) cannot pair the two sides and mislabels the target
  # as A. Read the rename-target set once from the unfiltered index instead.
  status=$(printf '%s\n' "$status_table" | awk -v f="$file" '$2==f || ($1 ~ /^R/ && $3==f) {print $1; exit}')
  case "$status" in
    A*)
      echo "ERROR: new file $file has $lines lines (max $max)" >&2
      errors=$((errors + 1))
      ;;
    *)
      # M / R (modified or moved) — grandfather rule: warn only.
      echo "WARN: $file has $lines lines (max $max) — existing/moved file, not blocking" >&2
      warnings=$((warnings + 1))
      ;;
  esac
done <<< "$changed_files"

if [ "$warnings" -gt 0 ]; then
  echo "($warnings warning(s) — existing files over the threshold, not blocking)" >&2
fi
if [ "$errors" -gt 0 ]; then
  echo "ERROR: $errors new file(s) exceed the line limit. Split them before committing." >&2
  exit 1
fi
exit 0
