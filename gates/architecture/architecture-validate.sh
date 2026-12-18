#!/usr/bin/env bash
# Validation gate for a repo's architecture record. Pack: architecture, rule arch-one-gate-command.
#
#   architecture-validate.sh [ROOT]
#
# Order: architecture-check.py (layers, ADRs, supersession, single adapter per SDK, exact pins), then one frozen
# lockfile check for each lockfile at ROOT: uv.lock -> `uv lock --check`, package-lock.json -> `npm ci --dry-run`,
# go.sum -> `go mod verify`. Every tool a present lockfile needs is checked before any step runs. A missing tool fails
# the gate with exit 127. Nothing is skipped. Every failure prints; the exit code is 1 when any step failed.
# Strict mode: every step that may fail is guarded (`|| status=1`), so the gate runs all steps, reports every failure, then exits 1.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${1:-.}"
cd "$ROOT" || {
  echo "architecture-validate: no such directory: $ROOT" >&2
  exit 2
}

need() { command -v "$1" >/dev/null 2>&1 || {
  echo "architecture-validate: missing tool: $1 (the gate never skips a step)" >&2
  exit 127
}; }

need python3
if [ -f uv.lock ]; then need uv; fi
if [ -f package-lock.json ]; then need npm; fi
if [ -f go.sum ]; then need go; fi

status=0
python3 "$HERE/architecture-check.py" . || status=1
if [ -f uv.lock ]; then
  uv lock --check || {
    echo "arch-lock-frozen uv.lock: uv lock --check failed, uv.lock does not match pyproject.toml; fix: run uv lock, then commit uv.lock"
    status=1
  }
fi
if [ -f package-lock.json ]; then
  npm ci --dry-run --ignore-scripts >/dev/null || {
    echo "arch-lock-frozen package-lock.json: npm ci --dry-run failed, the lockfile does not match package.json; fix: run npm install, then commit package-lock.json"
    status=1
  }
fi
if [ -f go.sum ]; then
  go mod verify >/dev/null || {
    echo "arch-lock-frozen go.sum: go mod verify failed; fix: run go mod tidy, then commit go.mod and go.sum"
    status=1
  }
fi
exit "$status"
