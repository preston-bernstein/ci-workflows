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
- T3 mitigated: inputs reach scripts through `env`. `gates/github-actions/workflow-check.py` fails CI on an expression inside a script.
- T4 mitigated: actions are pinned by commit, and `gates/tools/install.sh` checks each binary against a SHA-256.
- T5 open: nothing here scans for private hostnames. The review of each pull request is the only check.

## LLM / agent threats
This repo ships gate scripts and workflows. It runs no model and holds no agent. The gate `gates/agent-safety/agent-safety-check.py` reads the files of repos that call it and checks their agent setups. This section follows the OWASP LLM Top 10 (2026 edition) for the agents that use this repo.

- Prompt injection: the callers' agents read files from this public repo, and a pull request can put hostile text in one. Mitigated by review of each pull request and by callers' pins, which keep a new bundle out until a caller moves its pin. The scripts under `gates/` take no text from a model.
- Sensitive information disclosure: the repo is public, so a model or tool must never get a private value from it. Mitigated by T5 above: nothing private is committed here.
- Excessive agency: no script here acts for a model. An agent that runs a gate gets only the checks, which are read-only on the caller's repo. A caller sets its own agent permissions.
- Lethal trifecta (private data, untrusted content, external communication): this repo holds none of the three legs. It has no private data, and its scripts send nothing out except the download of a bundle by `gates/gates.sh`. A caller that gives an agent all three legs owns that risk. The gate `gates/agent-safety/agent-safety-check.py` flags that setup in the caller.
