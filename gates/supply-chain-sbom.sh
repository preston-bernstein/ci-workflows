#!/usr/bin/env bash
# Write a CycloneDX SBOM of a repo's lockfiles. Pack: supply-chain, rule sc-sbom. Not a gate: a CronJob or a CI job
# runs it and keeps the file as an artifact.
#
#   supply-chain-sbom.sh [ROOT [OUT_FILE]]
#
# Uses trivy offline (no DB needed). OUT_FILE defaults to ROOT/sbom.cdx.json. Exit 0 written, 2 bad arguments,
# 127 trivy missing.
set -euo pipefail

ROOT="${1:-.}"
OUT="${2:-$ROOT/sbom.cdx.json}"

command -v trivy >/dev/null 2>&1 || {
  echo "supply-chain-sbom: missing tool: trivy" >&2
  exit 127
}
[ -d "$ROOT" ] || {
  echo "supply-chain-sbom: $ROOT is not a folder" >&2
  exit 2
}

trivy fs --format cyclonedx --offline-scan --skip-db-update --skip-java-db-update --skip-version-check \
  --cache-backend memory --no-progress --quiet --skip-dirs '**/node_modules,**/.venv,**/.git' \
  --output "$OUT" "$ROOT"
echo "supply-chain-sbom: wrote $OUT"
