#!/usr/bin/env bash
# Validation gate for agent-written Dockerfiles and Compose files. Pack: docker, rule docker-one-gate-command.
#
#   docker-validate.sh [ROOT]
#
# Order: docker-check.py (digests, USER, layers, secrets, restart, healthcheck, limits) -> hadolint (Dockerfiles)
#        -> trivy config (misconfiguration scan; Trivy does not scan Compose files).
# Every tool is checked before any step runs. A missing tool fails the gate with exit 127. Nothing is skipped.
# Pin Trivy by version and verify its provenance: the March 2026 compromise poisoned mutable tags.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${1:-.}"
cd "$ROOT"

fail() {
  echo "docker-validate: $*" >&2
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
dockerfiles=()
while IFS= read -r f; do dockerfiles+=("$f"); done < <(
  find . -mindepth 1 "${prune[@]}" -type f \( -name 'Dockerfile' -o -name 'Dockerfile.*' -o -name '*.Dockerfile' -o -name '*.dockerfile' \) \
    ! -name '*.dockerignore' -print | sort
)
composes=()
while IFS= read -r f; do composes+=("$f"); done < <(
  find . -mindepth 1 "${prune[@]}" -type f \( -name 'docker-compose*.yml' -o -name 'docker-compose*.yaml' -o -name 'compose*.yml' -o -name 'compose*.yaml' \) -print | sort
)

if [ "${#dockerfiles[@]}" -eq 0 ] && [ "${#composes[@]}" -eq 0 ]; then
  echo "docker-validate: no Dockerfiles or Compose files, nothing to check"
  exit 0
fi

need python3
need trivy
[ "${#dockerfiles[@]}" -eq 0 ] || need hadolint
[ "${#composes[@]}" -eq 0 ] || need docker
[ -f "$HERE/docker-check.py" ] || fail "docker-check.py not found next to this script" 2

python3 "$HERE/docker-check.py" .
if [ "${#dockerfiles[@]}" -gt 0 ]; then
  step hook docker-hadolint "fix each hadolint finding above (its DL or SC code names the rule)" hadolint "${dockerfiles[@]}"
fi
# vendor/ and node_modules/ hold third-party files (a Go vendor dir carries upstream Dockerfiles), as the finds above prune.
# Pod host privilege (SYS_ADMIN, NET_RAW) in rendered Kubernetes manifests is kubernetes-k3s rule k8s-host-privilege,
# which knows user namespaces; Trivy does not. A repo with a kustomization or a chart hands those two checks over.
trivy_ignore=()
if [ -n "$(find . -mindepth 1 "${prune[@]}" -type f \( -name 'kustomization.yaml' -o -name 'kustomization.yml' -o -name 'Chart.yaml' \) -print | head -n 1)" ]; then
  trivy_ignore=(--ignore-policy "$HERE/trivy-k8s-host-privilege.rego")
fi
# `flux install --export` writes the controller manifests (gotk-components.yaml). They are upstream's: the roles and
# host settings cannot be narrowed here, and the repo never edits them. A file counts as Flux's own only when its first
# lines carry the export header (`# Flux Version: v...`) AND every YAML document in it is labelled
# `app.kubernetes.io/part-of: flux`, so a hand-written manifest with a copied header is still scanned.
flux_generated() {
  local f
  while IFS= read -r f; do
    grep -q '^# Flux Version: v' < <(head -n 5 "$f") || continue
    awk '
      function flush() { if (have) { docs++; if (labelled) both++ } have = 0; labelled = 0 }
      /^---[[:space:]]*$/ { flush(); next }
      /^[[:space:]]*[^#[:space:]]/ { have = 1 }
      /app\.kubernetes\.io\/part-of:[[:space:]]*flux[[:space:]]*$/ { labelled = 1 }
      END { flush(); exit !(docs > 0 && docs == both) }
    ' "$f" && printf '%s\n' "$f"
  done < <(find . -mindepth 1 "${prune[@]}" -type f \( -name '*.yaml' -o -name '*.yml' \) -print | sort)
}
trivy_skip=()
while IFS= read -r f; do trivy_skip+=(--skip-files "$f"); done < <(flux_generated)
step ci docker-trivy "fix each HIGH or CRITICAL misconfiguration trivy lists above" \
  trivy config --severity HIGH,CRITICAL --exit-code 1 --skip-dirs '**/vendor' --skip-dirs '**/node_modules' \
  ${trivy_skip[@]+"${trivy_skip[@]}"} ${trivy_ignore[@]+"${trivy_ignore[@]}"} .
echo "docker-validate: all checks passed"
