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

Gates: every `<gate>-validate.sh` in the bundle. `bash scripts/gates.sh matching` lists the gates that fit your repo.

## Run every gate that fits the repo

`bash scripts/gates.sh run --matching` runs the gate of each stack pack whose detect rule matches the repo. The rules are in `packs.json`, which agent-config generates from the packs, so nothing is copied by hand.

1. Run `bash scripts/gates.sh install --matching`, then `bash scripts/gates.sh run --matching`. In CI, call the reusable workflow instead: `uses: preston-bernstein/ci-workflows/.github/workflows/gates.yml@<full commit SHA> # gates-v<version>` (a SHA, never a tag; it must equal GATES_SHA in `.gates-pin`, and the comment lets Renovate bump both together). It also runs `npm ci` and `uv sync --locked` for every lockfile and, for a pip project, installs the package with all its extras into a venv on PATH.
2. To run more gates, list them in `.gates-extra` at the repo root, one name per line (`#` starts a comment). A repo can add gates and can never remove one. A `-gate` line is an error, and `.agent-packs.yaml` does not switch a gate off here.
3. A pack that matches but has no gate in the bundle fails the run and names the pack. It is never skipped.
4. `--tier hook|ci|nightly` and `-- ARGS` work as with named gates. `run --matching GATE...` adds the named gates too.

### Inputs of `gates.yml`

Every input below defaults to the old behavior. Pass them under `with:` in the caller.

| Input | Use it for |
|---|---|
| `runs-on`, `node-version`, `node-version-file`, `go-version`, `uv-version`, `java-version`, `fetch-depth`, `timeout-minutes` | The runner and the toolchains. |
| `lfs: true` | Fetch Git LFS files with the checkout (parquet test fixtures). |
| `submodules: true` or `recursive` | Check out submodules (a Hugo theme). |
| `rebuild-packages: 'better-sqlite3'` | Run `npm`, `pnpm` or `yarn rebuild` for the named packages after the install. The install keeps skipping install scripts. |
| `install-command: 'bash scripts/ci-install.sh'` | Replace the built-in lockfile installs, for example a hash-locked test venv. The job fails when the command fails. |
| `setup-command: 'bash scripts/ci-setup.sh'` | Run a script the repo owns after the install and before the gates, to install hugo or playwright browsers. |
| `test-env` | Set `NAME=value` lines for every later step, for example `PYTEST_TEST_BUDGET_S=900`, `OPENBLAS_CORETYPE=Haswell` and `PYTEST_ADDOPTS=-m "not audit"` (pytest reads it, so no separate args input). A line that is not `NAME=value` fails the job. |

Package caches (yarn, npm, pnpm, uv, pip) go under the runner's temp dir. A pool runner's home dir holds only 1 GiB, and a large yarn cache evicted the pod mid-install.

A `git+ssh://git@github.com/...` dependency clones over HTTPS: the workflow runs the `dep-auth` action before the install.

The installer provides `squawk` and `sqlfluff` (the `pg` gate) and Maven (the `java` gate; the JDK comes from `actions/setup-java` in the workflow). The `js`, `ts`, `react`, `py` and `core-logic` gates use the project's own `node_modules` or Python environment, so install the dependencies first. A missing tool fails the gate with exit 127, and the run fails: nothing is skipped.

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
