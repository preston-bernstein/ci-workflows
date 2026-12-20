#!/usr/bin/env bash
# Validation gate for agent-written TypeScript. Pack: typescript, rule ts-one-gate-command.
#
#   ts-validate.sh [ROOT]
#
# Order: test-strength static (shuffled tests, property tests) -> tsc --noEmit -> eslint . -> knip (dead code) -> vitest run
# -> test-strength coverage (changed lines) -> playwright test (only when TS_E2E=1).
# Copy test-strength-check.py next to this script. The vitest config must write coverage/coverage-final.json.
# Tools are the project's own, from node_modules/.bin (install with the lockfile first).
# Every tool is checked before any step runs. A missing tool fails the gate with exit 127. Nothing is skipped.
set -euo pipefail
# A git hook exports GIT_DIR, GIT_INDEX_FILE and the like. A test that runs git in a temp folder would inherit them
# and write into this repo instead, so drop git's repo-local variables before any tool runs.
while IFS= read -r v; do unset "$v"; done < <(git rev-parse --local-env-vars 2>/dev/null || true)

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${1:-.}"
cd "$ROOT"
# reset and coverage belong to the test step, which the hook tier skips: no report exists there, so they skip too.
strength() {
  case "$1:${GATE_TIER:-ci}" in reset:hook | coverage:hook) return 0 ;; esac
  python3 -I "$HERE/test-strength-check.py" ts "$1" .
}

fail() {
  echo "ts-validate: $*" >&2
  exit "${2:-1}"
}
# A finding line for an agent: <rule-id> <path>[:line] <what>; fix: <hint>.
finding() { printf '%s %s %s; fix: %s\n' "$1" "$2" "$3" "$4" >&2; }
# step TIER RULE HINT CMD...: run CMD unless GATE_TIER (hook, ci or nightly; default ci) is below TIER. When CMD fails, add a
# finding line after the tool's own output and keep its exit code.
step() {
  local tier="$1" rule="$2" hint="$3" code
  shift 3
  case "${GATE_TIER:-ci}:$tier" in hook:ci | hook:nightly | ci:nightly) return 0 ;; esac
  "$@" || {
    code=$?
    finding "$rule" . "$1${2:+ $2} failed (its output is above)" "$hint"
    exit "$code"
  }
}
BIN="$PWD/node_modules/.bin"
need_cmd() { command -v "$1" >/dev/null 2>&1 || fail "missing tool: $1 (the gate never skips a step)" 127; }
need() { [ -x "$BIN/$1" ] || fail "missing tool: $1 in node_modules/.bin (install dependencies first; the gate never skips a step)" 127; }

if [ ! -f tsconfig.json ]; then
  echo "ts-validate: no tsconfig.json, nothing to check"
  exit 0
fi

need_cmd python3
[ -f "$HERE/test-strength-check.py" ] || fail "test-strength-check.py is missing next to this script (copy it from the pack templates)" 2
need tsc
need eslint
need knip
need vitest
[ "${TS_E2E:-0}" != 1 ] || need playwright

strength static
step ci ts-strict-tsconfig "fix each type error above; never loosen tsconfig" "$BIN/tsc" --noEmit
step ci ts-typed-linting "fix each ESLint finding above; never disable a rule to pass" "$BIN/eslint" .
step ci ts-dead-code "delete the unused file, export or dependency that knip lists above" "$BIN/knip" --no-progress
strength reset
step ci ts-vitest "make the failing test above pass" "$BIN/vitest" run
strength coverage
if [ "${TS_E2E:-0}" = 1 ]; then step ci ts-playwright "make the failing end-to-end test above pass" "$BIN/playwright" test; fi
echo "ts-validate: all checks passed"
