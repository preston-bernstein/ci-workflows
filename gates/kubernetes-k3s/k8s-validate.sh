#!/usr/bin/env bash
# Validation gate for agent-written Kubernetes manifests. Pack: kubernetes-k3s, rule k8s-validation-gate.
#
#   k8s-validate.sh [ROOT]
#
# Order: render (kustomize build, helm template) -> kubeconform -> kube-linter -> conftest (per file, then combined) ->
#        kyverno test (when the tests dir exists) -> server dry-run (opt in).
# Every tool is checked before any step runs. A missing tool fails the gate with exit 127. Nothing is skipped.
# Env:
#   KUBERNETES_VERSION            schema version for kubeconform (default 1.34.0)
#   FLUX_SCHEMA_LOCATION          kubeconform schema template for Flux and other CRDs
#   KUBE_LINTER_CONFIG            default .kube-linter.yaml (a warning and kube-linter defaults when absent)
#   POLICY_DIR                    conftest policies (default policy; the gate fails when it is missing)
#   K8S_SCHEMA_DIR                local schemas for a host with no network (default /opt/pack-tools/k8s-schemas, used
#                                 when it exists): kubernetes/v<version>-standalone-strict/ and crds/<group>/
# A repo that keeps no copy of the pack's config says so in .k8s-config with the line K8S_PACK_CONFIG=1; the two
# defaults above then point at the policy/ and .kube-linter.yaml beside this script. The environment still wins.
#   KYVERNO_TESTS                 kyverno test dir (default policy/kyverno-tests)
#   K8S_VALIDATE_SERVER_DRY_RUN   1 = also run kubectl apply --dry-run=server on each rendered file
set -euo pipefail

ROOT="${1:-.}"
cd "$ROOT"
KUBERNETES_VERSION="${KUBERNETES_VERSION:-1.34.0}"
# The default holds {{ }}, so it lives in a single-quoted variable: inside ${VAR:-default} bash would end it at the first }.
ROOT_CONFIG=.k8s-config
K8S_SCHEMA_DIR="${K8S_SCHEMA_DIR:-/opt/pack-tools/k8s-schemas}"
custom_flux_schema="${FLUX_SCHEMA_LOCATION:-}"
DEFAULT_FLUX_SCHEMA='https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json'
FLUX_SCHEMA_LOCATION="${FLUX_SCHEMA_LOCATION:-$DEFAULT_FLUX_SCHEMA}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
default_linter_config=.kube-linter.yaml
default_policy_dir=policy
# read as text, never sourced: the file picks between two fixed choices
if [ -f "$ROOT_CONFIG" ] && grep -Eq '^K8S_PACK_CONFIG=1([[:space:]]|$)' "$ROOT_CONFIG"; then
  default_linter_config="$HERE/.kube-linter.yaml"
  default_policy_dir="$HERE/policy"
fi
KUBE_LINTER_CONFIG="${KUBE_LINTER_CONFIG:-$default_linter_config}"
POLICY_DIR="${POLICY_DIR:-$default_policy_dir}"
KYVERNO_TESTS="${KYVERNO_TESTS:-policy/kyverno-tests}"

fail() {
  echo "k8s-validate: $*" >&2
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

render_kustomize() { kustomize build "$1" >"$2"; } # DIR OUT
render_helm() { helm template "$1" >"$2"; }        # DIR OUT

# find_named NAME... : files with one of these names, skipping dot-dirs and vendored dirs
find_named() {
  local args=() n
  for n in "$@"; do
    if [ "${#args[@]}" -gt 0 ]; then args+=(-o); fi
    args+=(-name "$n")
  done
  find . -mindepth 1 \( -name '.*' -o -name node_modules -o -name vendor \) -prune -o -type f \( "${args[@]}" \) -print | sort
}

# portable to bash 3.2 (macOS /bin/bash has no mapfile, and "${empty[@]}" is an error under set -u there)
kustomizations=()
while IFS= read -r f; do kustomizations+=("$f"); done < <(find_named kustomization.yaml kustomization.yml Kustomization)
charts=()
while IFS= read -r f; do charts+=("$f"); done < <(find_named Chart.yaml)
if [ "${#kustomizations[@]}" -eq 0 ] && [ "${#charts[@]}" -eq 0 ]; then
  echo "k8s-validate: no manifests found (no kustomization.yaml or Chart.yaml), nothing to check"
  exit 0
fi

# every tool up front, so no step runs on a half-installed machine
need kubeconform
need kube-linter
need conftest
[ "${#kustomizations[@]}" -eq 0 ] || need kustomize
[ "${#charts[@]}" -eq 0 ] || need helm
[ ! -d "$KYVERNO_TESTS" ] || need kyverno
[ "${K8S_VALIDATE_SERVER_DRY_RUN:-0}" != 1 ] || need kubectl
[ -d "$POLICY_DIR" ] || fail "policy dir '$POLICY_DIR' is missing (copy templates/policy from the pack)" 2

# Local schemas, when the host has them. kubeconform ignores a schema it cannot find, so a missing version
# directory would check nothing and pass: that is a missing tool.
default_schema=default
if [ -d "$K8S_SCHEMA_DIR" ]; then
  version_dir="$K8S_SCHEMA_DIR/kubernetes/v${KUBERNETES_VERSION}-standalone-strict"
  [ -d "$version_dir" ] || fail "missing tool: schemas for kubernetes ${KUBERNETES_VERSION} ($version_dir)" 127
  default_schema="$K8S_SCHEMA_DIR/kubernetes/{{.NormalizedKubernetesVersion}}-standalone{{.StrictSuffix}}/{{.ResourceKind}}{{.KindSuffix}}.json"
  [ -n "$custom_flux_schema" ] \
    || FLUX_SCHEMA_LOCATION="$K8S_SCHEMA_DIR/crds/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json"
fi

OUT="$(mktemp -d)"
trap 'rm -rf "$OUT"' EXIT
rendered=()
n=0
for f in ${kustomizations[@]+"${kustomizations[@]}"}; do
  n=$((n + 1))
  step hook k8s-validation-gate "fix the kustomization so kustomize build renders it" render_kustomize "$(dirname "$f")" "$OUT/rendered-$n.yaml"
  rendered+=("$OUT/rendered-$n.yaml")
done
for f in ${charts[@]+"${charts[@]}"}; do
  n=$((n + 1))
  step hook k8s-validation-gate "fix the chart so helm template renders it" render_helm "$(dirname "$f")" "$OUT/rendered-$n.yaml"
  rendered+=("$OUT/rendered-$n.yaml")
done

step hook k8s-schema-valid "fix each manifest kubeconform rejects above (wrong field, kind or apiVersion)" \
  kubeconform -strict -summary -ignore-missing-schemas -kubernetes-version "$KUBERNETES_VERSION" \
  -schema-location "$default_schema" -schema-location "$FLUX_SCHEMA_LOCATION" "${rendered[@]}"

if [ -f "$KUBE_LINTER_CONFIG" ]; then
  step hook k8s-validation-gate "fix each kube-linter finding above; its check name says which rule" \
    kube-linter lint --config "$KUBE_LINTER_CONFIG" "${rendered[@]}"
else
  echo "k8s-validate: warning: $KUBE_LINTER_CONFIG not found, using kube-linter defaults (copy templates/.kube-linter.yaml)" >&2
  step hook k8s-validation-gate "fix each kube-linter finding above; its check name says which rule" kube-linter lint "${rendered[@]}"
fi

# policy runs on the raw files (Helm templates and the policy dir excluded) and on the rendered output
raw=()
while IFS= read -r f; do raw+=("$f"); done < <(
  find . -mindepth 1 \( -name '.*' -o -name node_modules -o -name vendor -o -name templates -o -path "./$POLICY_DIR" \) -prune \
    -o -type f \( -name '*.yaml' -o -name '*.yml' \) -print | sort
)
step hook k8s-validation-gate "fix each policy failure conftest lists above" \
  conftest test --policy "$POLICY_DIR" ${raw[@]+"${raw[@]}"} "${rendered[@]}"
# cross-document rules (package combined, such as k8s-hpa-owns-replicas) see every rendered document at once
step hook k8s-validation-gate "fix each policy failure conftest lists above" \
  conftest test --combine --namespace combined --policy "$POLICY_DIR" "${rendered[@]}"

if [ -d "$KYVERNO_TESTS" ]; then
  step ci k8s-psa-labels "fix the failing Kyverno test above, or the policy it covers" kyverno test "$KYVERNO_TESTS"
fi

if [ "${K8S_VALIDATE_SERVER_DRY_RUN:-0}" = 1 ]; then
  for f in "${rendered[@]}"; do
    step ci k8s-validation-gate "fix the manifest the API server rejects above" kubectl apply --dry-run=server -f "$f"
  done
fi

echo "k8s-validate: ok (${#rendered[@]} rendered, kubernetes $KUBERNETES_VERSION)"
