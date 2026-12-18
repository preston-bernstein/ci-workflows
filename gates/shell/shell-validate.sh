#!/usr/bin/env bash
# Validation gate for agent-written shell scripts. Pack: shell, rule sh-one-gate-command.
#
#   shell-validate.sh [ROOT]
#
# Order: bash -n syntax check -> shell-check.py -> shellcheck -x -> shfmt -d -> bats (when *.bats exist).
# Every tool is checked before any step runs. A missing tool fails the gate with exit 127. Nothing is skipped.
# Env:
#   SH_BASH   bash used for the syntax check (default /bin/bash, which is 3.2 on macOS)
set -euo pipefail
# A git hook exports GIT_DIR, GIT_INDEX_FILE and the like. A test that runs git in a temp folder would inherit them
# and write into this repo instead, so drop git's repo-local variables before any tool runs.
while IFS= read -r v; do unset "$v"; done < <(git rev-parse --local-env-vars 2>/dev/null || true)

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${1:-.}"
cd "$ROOT"
SH_BASH="${SH_BASH:-/bin/bash}"
[ -x "$SH_BASH" ] || SH_BASH=bash

# glob_regex GLOB: an anchored regex for an allow-file glob (`*` any run, `?` one character, the rest literal). Used instead of
# `case $path in $glob)`, which ShellCheck flags (SC2254) because it cannot tell a glob from a mistake.
glob_regex() {
  printf '^%s$' "$(printf '%s' "$1" | sed -e 's/[.+(){}|^$\\]/\\&/g' -e 's/\*/.*/g' -e 's/?/./g')"
}

fail() {
  echo "shell-validate: $*" >&2
  exit "${2:-1}"
}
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

prune=(\( -name node_modules -o -name vendor -o -name '.?*' \) -prune -o)
scripts=()
while IFS= read -r f; do scripts+=("$f"); done < <(
  find . -mindepth 1 "${prune[@]}" -type f \( -name '*.sh' -o -name '*.bash' \) -print | sort
)
bats_files=()
while IFS= read -r f; do bats_files+=("$f"); done < <(
  find . -mindepth 1 "${prune[@]}" -type f -name '*.bats' -print | sort
)

# .shell-allow: `<glob> <reason>` per line leaves vendored or template paths out of every step (shell-check.py reports a line with no reason).
# A git submodule (.gitmodules) is third-party code and is always left out.
skip_res=()
if [ -f .gitmodules ]; then
  while IFS= read -r sub; do
    if [ -n "$sub" ]; then skip_res+=("$(glob_regex "$sub/*")"); fi
  done < <(sed -n 's/^[[:space:]]*path[[:space:]]*=[[:space:]]*//p' .gitmodules | sed 's#/*$##')
fi
if [ -f .shell-allow ]; then
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in "" | "#"*) continue ;; esac
    read -r glob reason <<<"$line"
    if [ -n "${reason:-}" ]; then skip_res+=("$(glob_regex "$glob")"); fi
  done <.shell-allow
fi
if [ "${#skip_res[@]}" -gt 0 ]; then
  filter() {
    local f rel re keep
    for f in "$@"; do
      rel="${f#./}"
      keep=1
      for re in "${skip_res[@]+"${skip_res[@]}"}"; do
        if [[ $rel =~ $re ]]; then keep=0; fi
      done
      if [ "$keep" = 1 ]; then printf '%s\n' "$f"; fi
    done
  }
  filtered=()
  while IFS= read -r f; do filtered+=("$f"); done < <(filter "${scripts[@]+"${scripts[@]}"}")
  scripts=("${filtered[@]+"${filtered[@]}"}")
  filtered=()
  while IFS= read -r f; do filtered+=("$f"); done < <(filter "${bats_files[@]+"${bats_files[@]}"}")
  bats_files=("${filtered[@]+"${filtered[@]}"}")
fi

if [ "${#scripts[@]}" -eq 0 ]; then
  echo "shell-validate: no shell scripts, nothing to check"
  exit 0
fi

need python3
need shellcheck
need shfmt
[ "${#bats_files[@]}" -eq 0 ] || need bats
[ -f "$HERE/shell-check.py" ] || fail "shell-check.py not found next to this script" 2

for s in "${scripts[@]}"; do
  "$SH_BASH" -n "$s" || {
    finding sh-syntax-check "${s#./}" "syntax error (bash -n output is above)" "fix the syntax error"
    exit 1
  }
done
python3 "$HERE/shell-check.py" .
step hook sh-shellcheck "fix each shellcheck finding above (the SC code names the rule); quote every expansion" shellcheck -x "${scripts[@]}"
step hook sh-shfmt "run shfmt -w on the files in the diff above" shfmt -d "${scripts[@]}"
if [ "${#bats_files[@]}" -gt 0 ]; then
  step ci sh-bats-tests "make the failing bats test above pass" bats "${bats_files[@]}"
fi
echo "shell-validate: all checks passed"
