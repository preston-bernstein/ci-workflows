#!/usr/bin/env bash
# Install the pinned gate tools (linux amd64) into GATE_HOME and print the bin folder.
#
#   install.sh GATE|TOOL...    GATE: core gha go docker writing shell py logging core-logic performance git-workflow js ts
#                              k8s architecture. TOOL: python node actionlint hadolint trivy golangci-lint vale
#                              promtool go-arch-lint kubeconform kube-linter conftest kustomize helm kyverno. No
#                              argument installs everything.
#
# Owned by agent-config (skills/stack-grounding/gate-tools), written to the bundle by publish_gates.py. Do not edit it in
# ci-workflows. The js, ts, performance and architecture gates need no tool from here: js and ts use the project's own
# node_modules/.bin, architecture uses python3 plus the uv, npm or go the repo already has.
# scripts/gates.sh calls this with the gates a job runs. Every download is checked against a sha256 written here.
# Python tools come from requirements.txt (pip --require-hashes), Node tools from package-lock.json (npm ci).
# Go itself comes from actions/setup-go in CI and from your own install locally. To bump a binary, change its version
# and its hash together. On a Mac, install the tools with brew instead: this script only knows linux amd64.
set -euo pipefail

PROG="${0##*/}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GATE_HOME="${GATE_HOME:-$HOME/.cache/gate-tools}"
BIN="$GATE_HOME/bin"

ACTIONLINT_VERSION=1.7.12
ACTIONLINT_SHA256=8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8
HADOLINT_VERSION=2.15.1
HADOLINT_SHA256=c7187db94eeeeca956519a6af171adc31453941a1e777961f6e680f697c8c507
TRIVY_VERSION=0.76.2
TRIVY_SHA256=bc0fc726e017b8927a62b2d3531d7a84ee01769daf5c99ed866dced54089fdbf
GOLANGCI_VERSION=2.15.0
GOLANGCI_SHA256=9b7fe6a6bf6334b98decf8d86b11415ea7889afdabdd1959fdce23af2a9ebcea
VALE_VERSION=3.27.0
VALE_SHA256=c80d62f6bce87b81843ac5b512a26e63213927b957adba0a64fc594570da2000
GOARCHLINT_VERSION=1.19.3
GOARCHLINT_SHA256=fe51282173046a0f2d6f97a5d54505bef7e85fbb2090d411e74cbc8a31182db5
KUBECONFORM_VERSION=0.8.0
KUBECONFORM_SHA256=9bc2bffbf71f261128533edaf912153948b7ff238f9a531ae6d34466ec287883
KUBELINTER_VERSION=0.8.3
KUBELINTER_SHA256=1a6d8419b11971372971fdbc22682b684ebfb7cf1c39591662d1b6ca736c41df
CONFTEST_VERSION=0.71.1
CONFTEST_SHA256=c3f6b2a753bd56e377a1e51a95ae3e057f926f2e9139f7d5b5dfbbaf810f7985
KUSTOMIZE_VERSION=5.8.3
KUSTOMIZE_SHA256=cb9e31198d3f63b44848bd0afc4c8efc56e6cfef9c93a4a39a211940e6decd61
HELM_VERSION=4.3.3
HELM_SHA256=6cdf79e68da335e67f615c89c9ff090ff4733dbfef5ee8fd5f93ffbdd7460656
KYVERNO_VERSION=1.20.0
KYVERNO_SHA256=06b8f3ca7b5626473be8fb4d343ad54ab84e317142766f72420e7d44b80942e2
PROMTOOL_VERSION=3.17.0
PROMTOOL_SHA256=9a73a05033c76ccec9dba2285eabdd897d347186908fa79417356f915fdb9427

log() { printf '%s: %s\n' "$PROG" "$*" >&2; }
die() {
  log "error: $1"
  exit "${2:-1}"
}

fetch() { # URL SHA256 -> prints the downloaded file
  local file="$GATE_HOME/dl/${1##*/}"
  curl -fsSL --retry 3 --retry-all-errors --connect-timeout 15 "$1" -o "$file"
  echo "$2  $file" | sha256sum -c --quiet - || die "checksum mismatch for $1"
  echo "$file"
}

install_python() {
  python3 -m venv "$GATE_HOME/venv"
  "$GATE_HOME/venv/bin/pip" install --quiet --require-hashes -r "$HERE/requirements.txt"
  ln -sf "$GATE_HOME/venv/bin/lizard" "$GATE_HOME/venv/bin/zizmor" "$GATE_HOME/venv/bin/shellcheck" "$GATE_HOME/venv/bin/shfmt" "$GATE_HOME/venv/bin/lint-imports" "$BIN/"
}
install_node() {
  cp "$HERE/package.json" "$HERE/package-lock.json" "$GATE_HOME/"
  (cd "$GATE_HOME" && npm ci --ignore-scripts --no-audit --no-fund --quiet)
  ln -sf "$GATE_HOME/node_modules/.bin/jscpd" "$GATE_HOME/node_modules/.bin/bats" \
    "$GATE_HOME/node_modules/.bin/depcruise" "$GATE_HOME/node_modules/.bin/commitlint" "$BIN/"
}
install_actionlint() {
  tar -xzf "$(fetch "https://github.com/rhysd/actionlint/releases/download/v${ACTIONLINT_VERSION}/actionlint_${ACTIONLINT_VERSION}_linux_amd64.tar.gz" "$ACTIONLINT_SHA256")" -C "$BIN" actionlint
}
install_hadolint() {
  install -m 0755 "$(fetch "https://github.com/hadolint/hadolint/releases/download/v${HADOLINT_VERSION}/hadolint-linux-x86_64" "$HADOLINT_SHA256")" "$BIN/hadolint"
}
install_trivy() {
  tar -xzf "$(fetch "https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}/trivy_${TRIVY_VERSION}_Linux-64bit.tar.gz" "$TRIVY_SHA256")" -C "$BIN" trivy
}
install_golangci-lint() {
  tar -xzf "$(fetch "https://github.com/golangci/golangci-lint/releases/download/v${GOLANGCI_VERSION}/golangci-lint-${GOLANGCI_VERSION}-linux-amd64.tar.gz" "$GOLANGCI_SHA256")" \
    -C "$BIN" --strip-components=1 "golangci-lint-${GOLANGCI_VERSION}-linux-amd64/golangci-lint"
}
install_vale() {
  tar -xzf "$(fetch "https://github.com/errata-ai/vale/releases/download/v${VALE_VERSION}/vale_${VALE_VERSION}_Linux_64-bit.tar.gz" "$VALE_SHA256")" -C "$BIN" vale
}
install_promtool() {
  tar -xzf "$(fetch "https://github.com/prometheus/prometheus/releases/download/v${PROMTOOL_VERSION}/prometheus-${PROMTOOL_VERSION}.linux-amd64.tar.gz" "$PROMTOOL_SHA256")" \
    -C "$BIN" --strip-components=1 "prometheus-${PROMTOOL_VERSION}.linux-amd64/promtool"
}
install_go-arch-lint() {
  tar -xzf "$(fetch "https://github.com/fe3dback/go-arch-lint/releases/download/v${GOARCHLINT_VERSION}/go-arch-lint_${GOARCHLINT_VERSION}_linux_amd64.tar.gz" "$GOARCHLINT_SHA256")" -C "$BIN" go-arch-lint
}
install_kubeconform() {
  tar -xzf "$(fetch "https://github.com/yannh/kubeconform/releases/download/v${KUBECONFORM_VERSION}/kubeconform-linux-amd64.tar.gz" "$KUBECONFORM_SHA256")" -C "$BIN" kubeconform
}
install_kube-linter() {
  tar -xzf "$(fetch "https://github.com/stackrox/kube-linter/releases/download/v${KUBELINTER_VERSION}/kube-linter-linux.tar.gz" "$KUBELINTER_SHA256")" -C "$BIN" kube-linter
}
install_conftest() {
  tar -xzf "$(fetch "https://github.com/open-policy-agent/conftest/releases/download/v${CONFTEST_VERSION}/conftest_${CONFTEST_VERSION}_Linux_x86_64.tar.gz" "$CONFTEST_SHA256")" -C "$BIN" conftest
}
install_kustomize() {
  tar -xzf "$(fetch "https://github.com/kubernetes-sigs/kustomize/releases/download/kustomize%2Fv${KUSTOMIZE_VERSION}/kustomize_v${KUSTOMIZE_VERSION}_linux_amd64.tar.gz" "$KUSTOMIZE_SHA256")" -C "$BIN" kustomize
}
install_helm() {
  tar -xzf "$(fetch "https://get.helm.sh/helm-v${HELM_VERSION}-linux-amd64.tar.gz" "$HELM_SHA256")" -C "$BIN" --strip-components=1 linux-amd64/helm
}
install_kyverno() {
  tar -xzf "$(fetch "https://github.com/kyverno/kyverno/releases/download/v${KYVERNO_VERSION}/kyverno-cli_v${KYVERNO_VERSION}_linux_x86_64.tar.gz" "$KYVERNO_SHA256")" -C "$BIN" kyverno
}

tools_for() { # a gate name or a tool name -> the tools to install
  case "$1" in
    core) echo python node ;;
    gha) echo python actionlint ;;
    go) echo golangci-lint ;;
    docker) echo hadolint trivy ;;
    writing) echo vale ;;
    shell) echo python node ;;
    logging) echo promtool ;;
    core-logic) echo python node go-arch-lint golangci-lint ;;
    git-workflow) echo node ;;
    k8s) echo kubeconform kube-linter conftest kustomize helm kyverno ;;
    py | performance | js | ts | architecture) ;;
    python | node | actionlint | hadolint | trivy | golangci-lint | vale | promtool | go-arch-lint | kubeconform | kube-linter | conftest | kustomize | helm | kyverno) echo "$1" ;;
    *) die "unknown gate or tool: $1" 2 ;;
  esac
}

main() {
  local arg tool
  local -a wanted=()
  [ "$(uname -s)" = Linux ] && [ "$(uname -m)" = x86_64 ] || die "linux amd64 only; install the gate tools with your package manager" 2
  [ "$#" -gt 0 ] || set -- python node actionlint hadolint trivy golangci-lint vale promtool go-arch-lint kubeconform kube-linter conftest kustomize helm kyverno
  for arg in "$@"; do
    for tool in $(tools_for "$arg"); do
      case " ${wanted[*]:-} " in *" $tool "*) ;; *) wanted+=("$tool") ;; esac
    done
  done
  mkdir -p "$BIN" "$GATE_HOME/dl"
  for tool in "${wanted[@]:-}"; do
    [ -z "$tool" ] || "install_$tool"
  done
  echo "$BIN"
}

main "$@"
