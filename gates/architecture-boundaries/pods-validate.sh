#!/usr/bin/env bash
# Validation gate for an estate's pod manifest. Pack: architecture-boundaries, rule pods-one-gate-command.
#
#   pods-validate.sh [ROOT]
#
# Runs pods-check.py once for every docs/architecture/pods.yaml under ROOT (the pack detects the manifest at any depth).
# A repo with no manifest has nothing to check and fails: the gate never passes on an empty search. A missing python3
# or PyYAML fails with exit 127. Every manifest is checked; the exit code is 1 when any of them has a finding.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${1:-.}"
cd "$ROOT" || {
  echo "pods-validate: no such directory: $ROOT" >&2
  exit 2
}

command -v python3 >/dev/null 2>&1 || {
  echo "pods-validate: missing tool: python3 (the gate never skips a step)" >&2
  exit 127
}
python3 -c 'import yaml' 2>/dev/null || {
  echo "pods-validate: missing tool: PyYAML for python3 (the gate never skips a step)" >&2
  exit 127
}

manifests=()
while IFS= read -r m; do manifests+=("$m"); done < <(
  find . -mindepth 1 \( -name node_modules -o -name vendor -o -name '.*' \) -prune -o -type f -path '*/docs/architecture/pods.yaml' -print | sort
)
[ "${#manifests[@]}" -gt 0 ] || {
  echo "pods-manifest . no docs/architecture/pods.yaml found; fix: add the manifest (templates/pods.example.yaml) or drop the pack" >&2
  exit 1
}

status=0
for m in "${manifests[@]}"; do
  python3 "$HERE/pods-check.py" "${m%/docs/architecture/pods.yaml}" || status=1
done
exit "$status"
