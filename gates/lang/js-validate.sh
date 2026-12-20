#!/usr/bin/env bash
# Validation gate for agent-written JavaScript on Node. Pack: javascript-node, rule js-one-gate-command.
#
#   js-validate.sh [ROOT]
#
# Order: test-strength static (shuffled tests, property tests) -> package-check.mjs (package.json, lockfile, release age)
# -> eslint . -> knip (dead code) -> npm test -> test-strength coverage (changed lines).
# Copy test-strength-check.py next to this script. The test command must write coverage/coverage-final.json.
# Copy package-check.mjs to scripts/ in the project, or run from the gate bundle, which ships it. Tools are the project's own (node_modules/.bin).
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
  python3 -I "$HERE/test-strength-check.py" js "$1" .
}

fail() {
  echo "js-validate: $*" >&2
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
need_bin() { [ -x "$BIN/$1" ] || fail "missing tool: $1 in node_modules/.bin (install dependencies first; the gate never skips a step)" 127; }
need_cmd() { command -v "$1" >/dev/null 2>&1 || fail "missing tool: $1 (the gate never skips a step)" 127; }

if [ ! -f package.json ]; then
  echo "js-validate: no package.json, nothing to check"
  exit 0
fi

need_cmd node
need_cmd npm
need_cmd python3
[ -f "$HERE/test-strength-check.py" ] || fail "test-strength-check.py is missing next to this script (copy it from the pack templates)" 2
need_bin eslint
need_bin knip
# The project's own copy wins; a repo on the shared gate bundle has none and uses the one beside this script.
PACKAGE_CHECK=scripts/package-check.mjs
[ -f "$PACKAGE_CHECK" ] || PACKAGE_CHECK="$HERE/package-check.mjs"
[ -f "$PACKAGE_CHECK" ] || fail "package-check.mjs is missing (fetch the gate bundle, or copy it from the pack templates to scripts/)" 2

strength static
node "$PACKAGE_CHECK" .
step ci js-eslint-flat "fix each ESLint finding above; never disable a rule to pass" "$BIN/eslint" .
step ci js-dead-code "delete the unused file, export or dependency that knip lists above" "$BIN/knip" --no-progress
strength reset
step ci js-one-gate-command "make the failing test above pass" npm test
strength coverage
echo "js-validate: all checks passed"
