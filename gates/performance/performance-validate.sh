#!/usr/bin/env bash
# Validation gate for speed. Pack: performance, rules perf-static and perf-budget.
#
#   performance-validate.sh [ROOT]
#
# Runs perf-check.py (next to this script) on ROOT. With GATE_TIER=ci (the default) or nightly, and a
# .performance-config in ROOT, it also times ROOT against the merge base with PERF_BASE (default origin/main).
# Exit codes: 0 pass, 1 findings, 2 not set up, 127 tool missing. Nothing is skipped without a line that says so.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${1:-.}"
BASE_REF="${PERF_BASE:-origin/main}"
TIER="${GATE_TIER:-ci}"

fail() {
  echo "performance-validate: $*" >&2
  exit "${2:-1}"
}

for tool in python3 git; do
  command -v "$tool" >/dev/null 2>&1 || fail "missing tool: $tool (the gate never skips a step)" 127
done
for checker in perf-check.py perf-budget.py; do
  [ -f "$HERE/$checker" ] || fail "$checker not found next to this script" 2
done
case "$TIER" in
  hook | ci | nightly) ;;
  *) fail "GATE_TIER must be hook, ci or nightly" 2 ;;
esac

cd "$ROOT"
python3 -I "$HERE/perf-check.py" .

if [ "$TIER" = hook ]; then
  echo "performance-validate: budgets run in CI"
elif [ -f .performance-config ]; then
  base="$(git merge-base HEAD "$BASE_REF")" || fail "no merge base with $BASE_REF; fetch it first" 2
  if [ "$base" = "$(git rev-parse HEAD)" ]; then
    echo "performance-validate: HEAD is $BASE_REF, nothing to compare"
  else
    old="$(mktemp -d)"
    trap 'rm -rf "$old"' EXIT
    git archive "$base" | tar -x -C "$old"
    python3 -I "$HERE/perf-budget.py" --base "$old" --head .
  fi
fi
echo "performance-validate: all checks passed"
