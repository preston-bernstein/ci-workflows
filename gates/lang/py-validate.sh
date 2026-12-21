#!/usr/bin/env bash
# Validation gate for agent-written Python. Pack: python-uv, rule py-one-gate-command.
#
#   py-validate.sh [ROOT]
#
# Order: no new noqa -> test-strength static (shuffled tests, property tests) -> trusted wrappers -> ruff check -> ruff format --check -> vulture (dead code)
# -> type check -> pytest -> test-strength coverage (changed lines).
# Copy noqa-check.py, vulture-args.py, wrapper-check.py and test-strength-check.py next to this script. pytest must write coverage.xml (pytest-cov: --cov --cov-report=xml).
# With a uv.lock, every tool runs as `uv run --locked <tool>`, so it uses the locked environment.
# Without one, the tools must already be on PATH and the project installed there (pip install -e .).
# Every tool is checked before any step runs. A missing tool fails the gate with exit 127. Nothing is skipped.
# Env:
#   PY_TYPECHECKER   mypy or ty (default: mypy when pyproject.toml has [tool.mypy], ty when it has [tool.ty...])
#   PY_TYPECHECK_PATHS   what the type checker reads (default: src when it exists, else the checker reads its own config)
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
  python3 -I "$HERE/test-strength-check.py" py "$1" .
}

fail() {
  echo "py-validate: $*" >&2
  exit "${2:-1}"
}
need_cmd() { command -v "$1" >/dev/null 2>&1 || fail "missing tool: $1 (the gate never skips a step)" 127; }
need() { command -v "$1" >/dev/null 2>&1 || fail "missing tool: $1 (the gate never skips a step)" 127; }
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

if [ ! -f pyproject.toml ]; then
  echo "py-validate: no pyproject.toml, nothing to check"
  exit 0
fi

checker="${PY_TYPECHECKER:-}"
if [ -z "$checker" ]; then
  if grep -q '^\[tool\.mypy\]' pyproject.toml; then
    checker=mypy
  elif grep -q '^\[tool\.ty[].]' pyproject.toml; then
    checker=ty
  else
    fail "no type checker configured: add [tool.mypy] (strict) or [tool.ty] to pyproject.toml (see templates/pyproject.tooling.toml)" 2
  fi
fi
[ "$checker" = mypy ] || [ "$checker" = ty ] || fail "PY_TYPECHECKER must be mypy or ty, got '$checker'" 2
[ -d tests ] || fail "no tests/ directory: a feature ships with tests" 2
grep -q '^\[tool\.vulture\]' pyproject.toml \
  || fail "no dead-code check configured: add [tool.vulture] to pyproject.toml (see templates/pyproject.tooling.toml)" 2

need_cmd python3
[ -f "$HERE/noqa-check.py" ] || fail "noqa-check.py is missing next to this script (copy it from the pack templates)" 2
[ -f "$HERE/vulture-args.py" ] || fail "vulture-args.py is missing next to this script (copy it from the pack templates)" 2
[ -f "$HERE/wrapper-check.py" ] || fail "wrapper-check.py is missing next to this script (copy it from the pack templates)" 2
[ -f "$HERE/test-strength-check.py" ] || fail "test-strength-check.py is missing next to this script (copy it from the pack templates)" 2
RUN=()
if [ -f uv.lock ]; then
  need uv
  RUN=(uv run --locked)
else
  need ruff
  need vulture
  need "$checker"
  need pytest
fi

# PY_TYPECHECK_PATHS is a space-separated list. read -a splits it without globbing, so each path stays one word.
paths=()
if [ -n "${PY_TYPECHECK_PATHS+x}" ]; then
  read -r -a paths <<<"$PY_TYPECHECK_PATHS"
elif [ -d src ]; then
  paths=(src)
fi # no src/: the checker reads its own config ([tool.mypy] files, or ty's project discovery)
run() { "${RUN[@]+"${RUN[@]}"}" "$@"; }

# Test code is not production code. These rules guard untrusted input and shipped behavior, and make no sense in a test:
# S101 assert (the test mechanism), ANN (a test returns None and takes fixtures; mypy checks src), S105 S106 S107 (a fake
# password is a fixture), S108 (a fixed /tmp path in a fixture), S311 (random test data is not a secret), S324 (md5 or sha1
# as a fixture hash), S607 (a fixed command), S608 (SQL built from test constants). Anything else still applies in tests.
# `extend-` adds to the repo's own per-file-ignores. Why each one: templates/python-uv-detail.md.
test_codes='"S101", "ANN", "S105", "S106", "S107", "S108", "S311", "S324", "S607", "S608"'
test_globs=('tests/**' '**/tests/**' '**/test_*.py' '**/*_test.py' '**/conftest.py')
profile=""
for glob in "${test_globs[@]}"; do profile="${profile:+$profile, }\"$glob\" = [$test_codes]"; done
ruff_profile="lint.extend-per-file-ignores = {$profile}"
# vulture-args.py merges the pack's framework and stdlib callback defaults with the repo's own [tool.vulture] lists.
vulture_out="$(run python3 -I "$HERE/vulture-args.py" .)" || fail "vulture-args.py failed (its output is above)" 2
vulture_args=()
while IFS= read -r word; do [ -z "$word" ] || vulture_args+=("$word"); done <<<"$vulture_out"

if git rev-parse --verify --quiet "${NOQA_BASE:-origin/main}" >/dev/null 2>&1; then
  step hook py-no-noqa "fix the code instead of hiding the finding" python3 -I "$HERE/noqa-check.py" .
else
  echo "py-validate: no ${NOQA_BASE:-origin/main} here, so new noqa comments were not looked for"
fi
strength static
step hook py-trusted-wrapper "move the call into the wrapper module declared in [tool.python-uv.wrappers]" python3 -I "$HERE/wrapper-check.py" .
step hook py-ruff-ruleset "fix each ruff finding above; never add a blanket noqa" run ruff check --config "$ruff_profile" .
step hook py-ruff-ruleset "run ruff format ." run ruff format --check .
step hook py-dead-code "delete the unused code vulture lists above" run vulture ${vulture_args[@]+"${vulture_args[@]}"}
if [ "$checker" = ty ]; then
  step ci py-typecheck-strict "fix each type error above" run ty check "${paths[@]+"${paths[@]}"}"
else
  step ci py-typecheck-strict "fix each type error above" run mypy "${paths[@]+"${paths[@]}"}"
fi
strength reset
step ci py-pytest-strict "make the failing test above pass" run pytest -q
strength coverage
echo "py-validate: all checks passed"
