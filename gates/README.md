# gates

The stack-pack gate scripts, in one place. A repo fetches them at a pinned commit instead of copying about 120 files.

Authoring stays in agent-config (`skills/stack-grounding/packs`). Do not edit files here by hand: `publish_gates.py` writes
every file except `tools/` and this README, and `MANIFEST.json` names the pack versions it came from.

## Adopt in one pull request

1. Copy `gates.sh` to `scripts/gates.sh` in your repo.
2. Write `.gates-pin` with the version and the 40-character commit SHA of the `gates-v<version>` tag:

   ```
   # renovate: datasource=github-tags depName=preston-bernstein/ci-workflows extractVersion=^gates-v(?<version>.+)$
   GATES_VERSION=1.0.0
   GATES_SHA=<sha of the tag's commit>
   ```

3. Delete the copied gate files (`bash scripts/gates.sh adopt` lists them: it prints every file that is byte-identical to the bundle and that you can remove).
4. In CI and the pre-commit hook, run `bash scripts/gates.sh install <gates>` once, then `bash scripts/gates.sh run <gates>`.

Gates: `core gha go docker writing shell py logging layout repo-governance agent-safety supply-chain core-logic performance git-workflow js k8s architecture`.

## Layout

Each pack's files sit in a folder of their own (`core/`, `logging/`, `writing/` with its `styles/`, and so on). The language gates share `lang/`. `gates.sh`, `MANIFEST.json`, `SHA256SUMS`, `tiers.tsv`, this README and `tools/` sit at the top. `bash scripts/gates.sh path logging-check.py` prints the cached path of a file by its bare name.

## What stays in the repo

Only the repo's own settings: `.core-config`, `.core-allow`, `.core-baseline.json`, `.writing-allow`, `.shell-allow`,
`.golangci.yml`, `.hadolint.yaml`, `.github/zizmor.yml`, `.agent-packs.yaml`, and the pin.

## How it stays safe

- The pin is a commit SHA. A branch or tag is refused.
- The download is one `curl --retry 3 --retry-all-errors --connect-timeout 15` of the commit's tarball. Every file is then checked against `SHA256SUMS`; a mismatch refuses the bundle and caches nothing.
- Tool binaries (`tools/install.sh`) are checked against a sha256 written in that script. Python tools install with `--require-hashes`, Node tools with `npm ci`.
- The cache lives in `~/.cache/gates/<sha>`, outside the repo, so gates run offline after the first fetch.

## Change the bundle

1. Edit the pack in agent-config, bump its version, bump `version` in `gates-bundle.json`.
2. Run `publish_gates.py --to <this checkout>` and open a pull request here. Self-check runs every gate on a clean repo and on one violation each (`tests/test_gates_fail.py`).
3. After the merge, tag the merge commit `gates-v<version>`. Renovate opens the bump in each repo.
