#!/usr/bin/env bash
# Install the pinned gate tools (linux amd64) into GATE_HOME and print the bin folder.
#
#   install.sh GATE|TOOL...    GATE: core gha go docker writing shell py logging. TOOL: python node actionlint
#                              hadolint trivy golangci-lint vale promtool. No argument installs everything.
#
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
  ln -sf "$GATE_HOME/venv/bin/lizard" "$GATE_HOME/venv/bin/zizmor" "$GATE_HOME/venv/bin/shellcheck" "$GATE_HOME/venv/bin/shfmt" "$BIN/"
}
install_node() {
  cp "$HERE/package.json" "$HERE/package-lock.json" "$GATE_HOME/"
  (cd "$GATE_HOME" && npm ci --ignore-scripts --no-audit --no-fund --quiet)
  ln -sf "$GATE_HOME/node_modules/.bin/jscpd" "$GATE_HOME/node_modules/.bin/bats" "$BIN/"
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

tools_for() { # a gate name or a tool name -> the tools to install
  case "$1" in
    core) echo python node ;;
    gha) echo python actionlint ;;
    go) echo golangci-lint ;;
    docker) echo hadolint trivy ;;
    writing) echo vale ;;
    shell) echo python node ;;
    logging) echo promtool ;;
    py) ;;
    python | node | actionlint | hadolint | trivy | golangci-lint | vale | promtool) echo "$1" ;;
    *) die "unknown gate or tool: $1" 2 ;;
  esac
}

main() {
  local arg tool
  local -a wanted=()
  [ "$(uname -s)" = Linux ] && [ "$(uname -m)" = x86_64 ] || die "linux amd64 only; install the gate tools with your package manager" 2
  [ "$#" -gt 0 ] || set -- python node actionlint hadolint trivy golangci-lint vale promtool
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
