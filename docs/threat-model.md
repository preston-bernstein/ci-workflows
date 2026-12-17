---
reviewed: 2026-12-16
---
# Threat model

This covers the reusable workflows, the two composite actions and the gate bundle in this public repo.

## Assets
- The CI of every repo that calls a workflow or fetches the bundle.
- The read-only dependency token that the `vault-token` action writes on a runner.

## Entry points / trust boundaries
- E1 Pull requests to this repo. It is public, so anyone can open one.
- E2 The download of the bundle by `gates/gates.sh` in another repo.
- E3 Inputs that a caller passes to a reusable workflow.
- E4 Third-party actions and tools that the workflows install.

## Threats
- T1 (E1, tampering) A bad change reaches every repo that uses this one.
- T2 (E2, tampering) Someone changes the bundle on its way to a repo.
- T3 (E3, elevation) A crafted input runs as shell code on a runner.
- T4 (E4, tampering) A hijacked action or tool release runs in CI.
- T5 (E1, information disclosure) A private hostname, address or key is committed here.

## Mitigations
- T1 mitigated: callers pin a commit, so a merge here changes nothing until a caller moves its pin. `.github/CODEOWNERS` names the owner.
- T2 mitigated: `gates/gates.sh` refuses a branch or tag and checks each file against `gates/SHA256SUMS`.
- T3 mitigated: inputs reach scripts through `env`. `gates/workflow-check.py` fails CI on an expression inside a script.
- T4 mitigated: actions are pinned by commit, and `gates/tools/install.sh` checks each binary against a SHA-256.
- T5 open: nothing here scans for private hostnames. The review of each pull request is the only check.
