#!/usr/bin/env bash
# Validation gate for repo governance files. Pack: repo-governance, rules rg-security-policy, rg-codeowners,
# rg-dependency-update-tool, rg-license-file, rg-binary-artifacts and rg-waivers-need-reason.
#
#   repo-governance-validate.sh [ROOT]
#
# Runs repo-governance-check.py (next to this script) on ROOT. The checker reads ROOT/.repo-governance-config
# (`visibility: private|public`) and ROOT/.repo-governance-allow (binary waivers). It needs no network.
# Exit codes: 0 pass, 1 findings, 2 not set up (checker missing, or ROOT is not a git repo), 127 python3 missing.
# Nothing is skipped, except the CODEOWNERS high-risk coverage when .github/risk-zones.yaml is absent (a note on stderr).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${1:-.}"

fail() {
  echo "repo-governance-validate: $*" >&2
  exit "${2:-1}"
}

command -v python3 >/dev/null 2>&1 || fail "missing tool: python3 (the gate never skips a step)" 127
[ -f "$HERE/repo-governance-check.py" ] || fail "repo-governance-check.py not found next to this script" 2

status=0
python3 -I "$HERE/repo-governance-check.py" "$ROOT" || status=$?
[ "$status" -eq 0 ] || exit "$status"
echo "repo-governance-validate: all checks passed"
