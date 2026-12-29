#!/usr/bin/env bash
# Install the pinned gate tools (linux amd64 or arm64) into GATE_HOME and print the bin folder.
#
#   install.sh GATE|TOOL...    GATE: core gha go docker writing shell py logging core-logic performance git-workflow js ts
#                              k8s architecture pg java react pods. TOOL: python node maven gitleaks actionlint hadolint trivy golangci-lint vale
#                              promtool go-arch-lint kubeconform kube-linter conftest kustomize helm kyverno maven. No
#                              argument installs everything.
#
# Owned by agent-config (skills/stack-grounding/gate-tools), written to the bundle by publish_gates.py. Do not edit it in
# ci-workflows. The pg gate gets squawk and sqlfluff from the python tools and the java gate gets Maven (the JDK comes from
# the runner). The js, ts, performance, architecture, react and pods gates need no tool from here: js, ts and react use the project's own
# node_modules/.bin, architecture uses python3 plus the uv, npm or go the repo already has.
#   install.sh lock amd64|arm64 FILE [--check]    rewrite (or check) another lock file from the pins here
#
# scripts/gates.sh calls this with the gates a job runs. Every download is checked against a sha256 written here.
# A tool already on the runner at the pinned version is not downloaded (reuse_prebuilt).
# Python tools come from requirements.txt (pip --require-hashes), Node tools from package-lock.json (npm ci).
# Go itself comes from actions/setup-go in CI and from your own install locally. To bump a binary, change its version
# and its hash together. Each binary has an amd64 and an arm64 build, each with its own
# sha256 (X_SHA256 and X_SHA256_ARM64), picked by uname -m. A Mac installs the tools with brew instead: this script is Linux only.
set -euo pipefail

PROG="${0##*/}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GATE_HOME="${GATE_HOME:-$HOME/.cache/gate-tools}"
BIN="$GATE_HOME/bin"

ACTIONLINT_VERSION=1.7.12
ACTIONLINT_SHA256=8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8
ACTIONLINT_SHA256_ARM64=325e971b6ba9bfa504672e29be93c24981eeb1c07576d730e9f7c8805afff0c6
HADOLINT_VERSION=2.16.1
HADOLINT_SHA256=a61d39d96e6567f80066a978f37374116392ebae7024f1e09130eb1c96402244
HADOLINT_SHA256_ARM64=1456de767eff1cdd566a4a2f73d600f98d9f7af7e010212de98b40a02e02802e
TRIVY_VERSION=0.77.0
TRIVY_SHA256=c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6
TRIVY_SHA256_ARM64=fd74c0251b136a68532f1cdbe38c3a52c2da1b4f11b0b81f643babfbc36ca595
GOLANGCI_VERSION=2.15.0
GOLANGCI_SHA256=9b7fe6a6bf6334b98decf8d86b11415ea7889afdabdd1959fdce23af2a9ebcea
GOLANGCI_SHA256_ARM64=b4d8f17068b35ee6060cc2f69a16fb48740d706fbba81661c318649c114a6998
VALE_VERSION=3.30.0
VALE_SHA256=7405d6da97dc2484650a96fefad003f844ff968def2d7a816e6953f001ab4819
VALE_SHA256_ARM64=0ca729cfa7bf51f92033c7524a1c8ec9dfe8f6636935de0dc87d8a77ff5b0584
GOARCHLINT_VERSION=1.19.3
GOARCHLINT_SHA256=fe51282173046a0f2d6f97a5d54505bef7e85fbb2090d411e74cbc8a31182db5
GOARCHLINT_SHA256_ARM64=8addd2e70e254520e164ddf63cd690bdd40bb57f797199ceac684ffe1ca4e72a
KUBECONFORM_VERSION=0.8.0
KUBECONFORM_SHA256=9bc2bffbf71f261128533edaf912153948b7ff238f9a531ae6d34466ec287883
KUBECONFORM_SHA256_ARM64=1f53fc8e81258197a35e8603054162a5af1de8c5af13746c71ab680d9534ed87
KUBELINTER_VERSION=0.8.3
KUBELINTER_SHA256=1a6d8419b11971372971fdbc22682b684ebfb7cf1c39591662d1b6ca736c41df
KUBELINTER_SHA256_ARM64=802e1b09eabd08f6f0a060a6b8ab2bf7bc7e6bf4f673bb2692303704c84b3e22
CONFTEST_VERSION=0.71.1
CONFTEST_SHA256=c3f6b2a753bd56e377a1e51a95ae3e057f926f2e9139f7d5b5dfbbaf810f7985
CONFTEST_SHA256_ARM64=218c682e110ae7e826dc14a746a6f9b43eb782643dbe730b771fd305634e3f47
KUSTOMIZE_VERSION=5.8.3
KUSTOMIZE_SHA256=cb9e31198d3f63b44848bd0afc4c8efc56e6cfef9c93a4a39a211940e6decd61
KUSTOMIZE_SHA256_ARM64=9867b76482cfc6d25b546abc1d2b5a32bd137505aba640649b4b378f64f6d68f
HELM_VERSION=4.3.3
HELM_SHA256=6cdf79e68da335e67f615c89c9ff090ff4733dbfef5ee8fd5f93ffbdd7460656
HELM_SHA256_ARM64=4df87b2eb63600185b960efb3eb16524e4cc50a0165555943639fae4ca462637
KYVERNO_VERSION=1.20.0
KYVERNO_SHA256=06b8f3ca7b5626473be8fb4d343ad54ab84e317142766f72420e7d44b80942e2
KYVERNO_SHA256_ARM64=7d002205369f8ebb8a5570efb6a1bfc4fa02e67ca74d6d8cf2f27783e0e54759
MAVEN_VERSION=3.9.9
MAVEN_SHA256=7a9cdf674fc1703d6382f5f330b3d110ea1b512b51f1652846d9e4e8a588d766
GITLEAKS_VERSION=8.30.1
GITLEAKS_SHA256=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb
GITLEAKS_SHA256_ARM64=e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080
PROMTOOL_VERSION=3.17.0
PROMTOOL_SHA256=9a73a05033c76ccec9dba2285eabdd897d347186908fa79417356f915fdb9427
PROMTOOL_SHA256_ARM64=149efa3659ecb9b656f49ed1c3f6527e5d069730a0f7f54e072afa8f2377ae04

# Maven's binary archive is plain Java, so one hash serves both CPUs (it has no _ARM64 twin).
# Read through sha() by name, so they are exported to keep shellcheck from calling them unused.
export MAVEN_SHA256 GITLEAKS_SHA256 GITLEAKS_SHA256_ARM64 ACTIONLINT_SHA256 ACTIONLINT_SHA256_ARM64 HADOLINT_SHA256 HADOLINT_SHA256_ARM64 TRIVY_SHA256 TRIVY_SHA256_ARM64 \
  GOLANGCI_SHA256 GOLANGCI_SHA256_ARM64 VALE_SHA256 VALE_SHA256_ARM64 GOARCHLINT_SHA256 GOARCHLINT_SHA256_ARM64 \
  KUBECONFORM_SHA256 KUBECONFORM_SHA256_ARM64 KUBELINTER_SHA256 KUBELINTER_SHA256_ARM64 CONFTEST_SHA256 \
  CONFTEST_SHA256_ARM64 KUSTOMIZE_SHA256 KUSTOMIZE_SHA256_ARM64 HELM_SHA256 HELM_SHA256_ARM64 KYVERNO_SHA256 \
  KYVERNO_SHA256_ARM64 PROMTOOL_SHA256 PROMTOOL_SHA256_ARM64

log() { printf '%s: %s\n' "$PROG" "$*" >&2; }
die() {
  log "error: $1"
  exit "${2:-1}"
}

host_arch() { # uname -m -> amd64 or arm64; any other CPU has no pinned build
  case "$(uname -m)" in
    x86_64 | amd64) echo amd64 ;;
    aarch64 | arm64) echo arm64 ;;
    *) return 1 ;;
  esac
}
# The vendors spell the CPU four ways: amd64, x86_64, 64bit and none. Set once, used by each installer below.
set_arch() { # [amd64|arm64]: this host's CPU unless one is named
  GOARCH="${1:-$(host_arch)}" || die "unsupported CPU $(uname -m): the gate tools have linux amd64 and arm64 builds only" 2
  if [ "$GOARCH" = arm64 ]; then
    ALT=arm64 GITLEAKS_OS=arm64 TRIVY_OS=Linux-ARM64 VALE_OS=Linux_arm64 KUBELINTER_OS=linux_arm64
  else
    ALT=x86_64 GITLEAKS_OS=x64 TRIVY_OS=Linux-64bit VALE_OS=Linux_64-bit KUBELINTER_OS=linux
  fi
}
sha() { # TOOL -> the pinned sha256 of its build for this CPU
  local var="${1}_SHA256"
  [ "$GOARCH" = arm64 ] && var="${var}_ARM64"
  echo "${!var}"
}

fetch() { # URL SHA256 -> prints the downloaded file
  local file="$GATE_HOME/dl/${1##*/}" cached="${JOB_CACHE_DIR:+$JOB_CACHE_DIR/gate-downloads/$2}"
  # A runner keeps JOB_CACHE_DIR between jobs. A cached copy is checked against the pin like a fresh download.
  if [ -n "$cached" ] && cp "$cached" "$file" 2>/dev/null && echo "$2  $file" | sha256sum -c --quiet - >/dev/null 2>&1; then
    echo "$file"
    return 0
  fi
  # Some GitHub CDN addresses serve 100 KB/s or stall. A slow transfer is dropped early and retried on a new connection.
  local max="${GATE_DOWNLOAD_MAX_S:-120}"
  curl -fsSL --retry 3 --retry-all-errors --connect-timeout 15 --retry-max-time "$max" --max-time "$max" \
    --speed-limit 102400 --speed-time 20 "$1" -o "$file"
  echo "$2  $file" | sha256sum -c --quiet - || die "checksum mismatch for $1"
  [ -z "$cached" ] || cache_put "$file" "$cached"
  echo "$file"
}
cache_put() { # FILE DEST: a rename, so another job never reads a half-written file. A cache that fails is not an error.
  local tmp="$2.$$"
  { mkdir -p "${2%/*}" && cp "$1" "$tmp" && mv -f "$tmp" "$2"; } 2>/dev/null || rm -f "$tmp"
}

install_python() {
  python3 -m venv "$GATE_HOME/venv"
  "$GATE_HOME/venv/bin/pip" install --quiet --require-hashes -r "$HERE/requirements.txt"
  ln -sf "$GATE_HOME/venv/bin/lizard" "$GATE_HOME/venv/bin/zizmor" "$GATE_HOME/venv/bin/shellcheck" "$GATE_HOME/venv/bin/shfmt" "$GATE_HOME/venv/bin/lint-imports" \
    "$GATE_HOME/venv/bin/sqlfluff" "$GATE_HOME/venv/bin/squawk" "$BIN/"
}
install_node() {
  cp "$HERE/package.json" "$HERE/package-lock.json" "$GATE_HOME/"
  (cd "$GATE_HOME" && npm ci --ignore-scripts --no-audit --no-fund --quiet)
  ln -sf "$GATE_HOME/node_modules/.bin/jscpd" "$GATE_HOME/node_modules/.bin/bats" \
    "$GATE_HOME/node_modules/.bin/depcruise" "$GATE_HOME/node_modules/.bin/commitlint" "$BIN/"
}
install_maven() { # a JDK comes from the runner (actions/setup-java in CI); this is the build tool only
  local tree="$GATE_HOME/maven"
  rm -rf "$tree"
  mkdir -p "$tree"
  tar -xzf "$(fetch "https://repo.maven.apache.org/maven2/org/apache/maven/apache-maven/${MAVEN_VERSION}/apache-maven-${MAVEN_VERSION}-bin.tar.gz" "$MAVEN_SHA256")" \
    -C "$tree" --strip-components=1
  ln -sf "$tree/bin/mvn" "$BIN/mvn"
}
# url TOOL: the download of its pinned build for this CPU. member TOOL: the file wanted inside that archive.
url() {
  case "$1" in
    actionlint) echo "https://github.com/rhysd/actionlint/releases/download/v${ACTIONLINT_VERSION}/actionlint_${ACTIONLINT_VERSION}_linux_${GOARCH}.tar.gz" ;;
    hadolint) echo "https://github.com/hadolint/hadolint/releases/download/v${HADOLINT_VERSION}/hadolint-linux-${ALT}" ;;
    trivy) echo "https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}/trivy_${TRIVY_VERSION}_${TRIVY_OS}.tar.gz" ;;
    golangci-lint) echo "https://github.com/golangci/golangci-lint/releases/download/v${GOLANGCI_VERSION}/golangci-lint-${GOLANGCI_VERSION}-linux-${GOARCH}.tar.gz" ;;
    vale) echo "https://github.com/errata-ai/vale/releases/download/v${VALE_VERSION}/vale_${VALE_VERSION}_${VALE_OS}.tar.gz" ;;
    gitleaks) echo "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_${GITLEAKS_OS}.tar.gz" ;;
    promtool) echo "https://github.com/prometheus/prometheus/releases/download/v${PROMTOOL_VERSION}/prometheus-${PROMTOOL_VERSION}.linux-${GOARCH}.tar.gz" ;;
    go-arch-lint) echo "https://github.com/fe3dback/go-arch-lint/releases/download/v${GOARCHLINT_VERSION}/go-arch-lint_${GOARCHLINT_VERSION}_linux_${GOARCH}.tar.gz" ;;
    kubeconform) echo "https://github.com/yannh/kubeconform/releases/download/v${KUBECONFORM_VERSION}/kubeconform-linux-${GOARCH}.tar.gz" ;;
    kube-linter) echo "https://github.com/stackrox/kube-linter/releases/download/v${KUBELINTER_VERSION}/kube-linter-${KUBELINTER_OS}.tar.gz" ;;
    conftest) echo "https://github.com/open-policy-agent/conftest/releases/download/v${CONFTEST_VERSION}/conftest_${CONFTEST_VERSION}_Linux_${ALT}.tar.gz" ;;
    kustomize) echo "https://github.com/kubernetes-sigs/kustomize/releases/download/kustomize%2Fv${KUSTOMIZE_VERSION}/kustomize_v${KUSTOMIZE_VERSION}_linux_${GOARCH}.tar.gz" ;;
    helm) echo "https://get.helm.sh/helm-v${HELM_VERSION}-linux-${GOARCH}.tar.gz" ;;
    kyverno) echo "https://github.com/kyverno/kyverno/releases/download/v${KYVERNO_VERSION}/kyverno-cli_v${KYVERNO_VERSION}_linux_${ALT}.tar.gz" ;;
  esac
}
member() {
  case "$1" in
    golangci-lint) echo "golangci-lint-${GOLANGCI_VERSION}-linux-${GOARCH}/golangci-lint" ;;
    promtool) echo "prometheus-${PROMTOOL_VERSION}.linux-${GOARCH}/promtool" ;;
    helm) echo "linux-${GOARCH}/helm" ;;
    *) echo "$1" ;;
  esac
}
var_of() { # TOOL -> the prefix of its *_VERSION and *_SHA256
  case "$1" in
    golangci-lint) echo GOLANGCI ;;
    go-arch-lint) echo GOARCHLINT ;;
    kube-linter) echo KUBELINTER ;;
    *) tr '[:lower:]' '[:upper:]' <<<"$1" ;;
  esac
}
download() { fetch "$(url "$1")" "$(sha "$(var_of "$1")")"; }
unpack() { # TOOL [STRIP]: the one member of its archive, into BIN
  tar -xzf "$(download "$1")" -C "$BIN" --strip-components="${2:-0}" "$(member "$1")"
}
install_actionlint() { unpack actionlint; }
install_hadolint() { install -m 0755 "$(download hadolint)" "$BIN/hadolint"; }
install_trivy() { unpack trivy; }
install_golangci-lint() { unpack golangci-lint 1; }
install_vale() { unpack vale; }
install_gitleaks() { unpack gitleaks; }
install_promtool() { unpack promtool 1; }
install_go-arch-lint() { unpack go-arch-lint; }
install_kubeconform() { unpack kubeconform; }
install_kube-linter() { unpack kube-linter; }
install_conftest() { unpack conftest; }
install_kustomize() { unpack kustomize; }
install_helm() { unpack helm 1; }
install_kyverno() { unpack kyverno; }

# Lock lines are "NAME KIND SHA256 URL" (KIND is `file` or `tar:MEMBER`), the format the CI runner's installer reads.
LOCK_TOOLS='actionlint hadolint trivy golangci-lint vale gitleaks promtool go-arch-lint kubeconform kube-linter conftest kustomize helm kyverno'
lock_line() { # TOOL
  local kind
  if [ "$1" = hadolint ]; then
    kind="file"
  else
    kind="tar:$(member "$1")"
  fi
  echo "$1 $kind $(sha "$(var_of "$1")") $(url "$1")"
}
# lock ARCH FILE [--check]: give every line of FILE that names a tool pinned here this pin; other lines stay. --check
# writes nothing and fails when a line differs. So this script is the only place a version is edited.
cmd_lock() { # tmp stays global: the EXIT trap removes it after this function returns
  local file="${2:-}" check="${3:-}" line name want
  local -a drifted=()
  case "${1:-}" in
    amd64 | arm64) set_arch "$1" ;;
    *) die "usage: $PROG lock amd64|arm64 FILE [--check]" 2 ;;
  esac
  [ -f "$file" ] || die "no lock file: $file" 2
  tmp="$(mktemp)"
  trap 'rm -f "$tmp"' EXIT
  while IFS= read -r line || [ -n "$line" ]; do
    name="${line%% *}"
    case " $LOCK_TOOLS " in
      *" $name "*)
        want="$(lock_line "$name")"
        [ "$line" = "$want" ] || drifted+=("$name")
        line="$want"
        ;;
    esac
    printf '%s\n' "$line"
  done <"$file" >"$tmp"
  if [ "$check" = --check ]; then
    [ "${#drifted[@]}" -eq 0 ] || die "$file differs from the bundle's pins for: ${drifted[*]}; run: $PROG lock $1 $file"
    return 0
  fi
  cat "$tmp" >"$file"
}

# A tool the runner host or image already holds was installed there, root-owned and checked against a sha256, so a job
# uses it instead of downloading it again. It counts only when the job cannot write it and it reports the pinned version.
# Anything else is downloaded. One line per tool: name, its *_VERSION prefix, the arguments that print the version.
PREBUILT_DIRS="${GATE_PREBUILT_DIRS-/opt/gate-tools/bin:/opt/gh-runner/tools/current/bin}"
VERSION_COMMANDS='actionlint ACTIONLINT -version
hadolint HADOLINT --version
trivy TRIVY --version
golangci-lint GOLANGCI --version
vale VALE --version
gitleaks GITLEAKS version
promtool PROMTOOL --version
go-arch-lint GOARCHLINT version
kubeconform KUBECONFORM -v
kube-linter KUBELINTER version
conftest CONFTEST --version
kustomize KUSTOMIZE version
helm HELM version --short
kyverno KYVERNO version'

reuse_prebuilt() { # TOOL -> links it into BIN and succeeds, or fails
  local tool="$1" row var want dir out
  local -a args dirs
  row="$(grep "^$tool " <<<"$VERSION_COMMANDS")" || return 1
  read -r -a args <<<"$row"
  var="${args[1]}_VERSION"
  want="${!var//./\\.}"
  IFS=: read -r -a dirs <<<"$PREBUILT_DIRS"
  for dir in "${dirs[@]:-}"; do
    [ -x "$dir/$tool" ] && [ ! -w "$dir/$tool" ] && [ ! -w "$dir" ] || continue
    out="$("$dir/$tool" "${args[@]:2}" 2>&1)" || continue
    grep -qE "(^|[^0-9.])$want([^0-9.]|$)" <<<"$out" || continue
    ln -sf "$dir/$tool" "$BIN/$tool"
    log "$tool: using $dir/$tool"
    return 0
  done
  return 1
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
    supply-chain) echo gitleaks trivy ;;
    layout | repo-governance | agent-safety) ;; # python3 from the runner is all they need
    core-logic) echo python node go-arch-lint golangci-lint ;;
    git-workflow) echo node ;;
    k8s) echo kubeconform kube-linter conftest kustomize helm kyverno ;;
    pg) echo python ;;
    java) echo maven ;;
    py | performance | js | ts | architecture | react | pods) ;;
    python | node | maven | gitleaks | actionlint | hadolint | trivy | golangci-lint | vale | promtool | go-arch-lint | kubeconform | kube-linter | conftest | kustomize | helm | kyverno) echo "$1" ;;
    *) die "unknown gate or tool: $1" 2 ;;
  esac
}

main() {
  local arg tool
  local -a wanted=()
  if [ "${1:-}" = lock ]; then
    shift
    cmd_lock "$@"
    return
  fi
  [ "$(uname -s)" = Linux ] || die "linux only; install the gate tools with your package manager" 2
  set_arch
  [ "$#" -gt 0 ] || set -- python node maven gitleaks actionlint hadolint trivy golangci-lint vale promtool go-arch-lint kubeconform kube-linter conftest kustomize helm kyverno
  for arg in "$@"; do
    for tool in $(tools_for "$arg"); do
      case " ${wanted[*]:-} " in *" $tool "*) ;; *) wanted+=("$tool") ;; esac
    done
  done
  mkdir -p "$BIN" "$GATE_HOME/dl"
  for tool in "${wanted[@]:-}"; do
    [ -z "$tool" ] || reuse_prebuilt "$tool" || "install_$tool"
  done
  echo "$BIN"
}

main "$@"
