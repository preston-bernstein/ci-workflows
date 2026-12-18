#!/usr/bin/env bash
# Validation gate for agent definitions. Pack: agent-safety, rules as-trifecta, as-secrets-denied, as-sandbox and
# as-waivers-need-reason.
#
#   agent-safety-validate.sh [ROOT]
#
# Runs agent-safety-check.py (next to this script, with agent-safety-map.json) on ROOT. The checker reads
# ROOT/.agent-safety-allow (waivers) and ROOT/.agent-safety-config (tools the shared map does not know). It needs
# no network. A repo with no agent definitions passes. Exit codes: 0 pass, 1 findings, 2 not set up (checker or map
# missing, or ROOT is not a git repo), 127 python3 missing.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${1:-.}"

fail() {
  echo "agent-safety-validate: $*" >&2
  exit "${2:-1}"
}

command -v python3 >/dev/null 2>&1 || fail "missing tool: python3 (the gate never skips a step)" 127
for needed in agent-safety-check.py agent-safety-map.json; do
  [ -f "$HERE/$needed" ] || fail "$needed not found next to this script" 2
done

status=0
python3 -I "$HERE/agent-safety-check.py" "$ROOT" || status=$?
[ "$status" -eq 0 ] || exit "$status"
echo "agent-safety-validate: all checks passed"
