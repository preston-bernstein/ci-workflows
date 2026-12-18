#!/usr/bin/env bash
# Pre-commit hook snippet: scan the staged changes for secrets. Pack: supply-chain, rule sc-secrets.
# Add this line to .githooks/pre-commit (the core pack's hook runs the gates; this one is the fast secret check):
#   bash scripts/supply-chain-pre-commit.sh
# A hook can be skipped, so CI must run supply-chain-validate.sh too. Works offline. The secret is never printed.
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
command -v gitleaks >/dev/null 2>&1 || {
  echo "supply-chain-pre-commit: missing tool: gitleaks" >&2
  exit 127
}

args=(git --pre-commit --staged --redact --no-banner --log-level error "$ROOT")
[ ! -f "$ROOT/.gitleaks.toml" ] || args+=(--config "$ROOT/.gitleaks.toml")
[ ! -f "$ROOT/.gitleaksignore" ] || args+=(--gitleaks-ignore-path "$ROOT/.gitleaksignore")
gitleaks "${args[@]}" || {
  echo "supply-chain-pre-commit: sc-secrets: a secret is staged. Fix: remove it and rotate the credential." >&2
  exit 1
}
