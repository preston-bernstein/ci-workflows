"""gates.yml is the one-line CI step: it installs and runs the matching gates, and nothing else."""
import re
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parent.parent / ".github/workflows/gates.yml"
DOC = yaml.safe_load(WORKFLOW.read_text())


def steps():
    return DOC["jobs"]["gates"]["steps"]


def test_it_is_a_reusable_workflow_with_read_only_permissions():
    assert "workflow_call" in DOC[True]
    assert DOC["permissions"] == {"contents": "read"}


def test_it_installs_tools_then_dependencies_then_runs_the_matching_gates_with_no_way_to_pick_gates():
    commands = [s["run"] for s in steps() if "run" in s]
    assert commands[0] == "bash scripts/gates.sh install --matching"
    assert commands[-1] == "bash scripts/gates.sh run --matching"
    assert len(commands) == 8, "between the two: corepack, test env, trivy DB, install, rebuild and setup command"
    assert not {"gates", "skip", "exclude"} & set(DOC[True]["workflow_call"]["inputs"])


def deps_script():
    return next(s["run"] for s in steps() if s.get("name", "").startswith("Install the project"))


def test_the_dependencies_step_installs_what_the_js_ts_py_and_core_logic_gates_read():
    script = deps_script()
    assert "npm ci" in script and "package-lock.json" in script
    assert "uv sync --locked" in script and "uv.lock" in script
    assert re.search(r"pip\"? install", script) and "GITHUB_PATH" in script


def test_a_failed_dependency_install_fails_the_job():
    script = deps_script()
    assert script.startswith("set -euo pipefail") and "|| true" not in script


def test_the_toolchains_come_from_pinned_setup_actions():
    names = {s["uses"].split("@")[0] for s in steps() if "uses" in s}
    assert {"actions/setup-node", "astral-sh/setup-uv", "actions/setup-java", "actions/setup-go"} <= names


def test_every_action_is_pinned_to_a_full_sha_and_checkout_keeps_no_credentials():
    uses = [s for s in steps() if "uses" in s]
    assert uses and all(re.search(r"@[0-9a-f]{40}$", s["uses"]) for s in uses)
    checkout = next(s for s in uses if s["uses"].startswith("actions/checkout"))
    assert checkout["with"]["persist-credentials"] is False


def test_the_job_runs_where_the_caller_says():
    assert DOC[True]["workflow_call"]["inputs"]["runs-on"]["type"] == "string"
    assert DOC[True]["workflow_call"]["inputs"]["runs-on"]["default"] == "ubuntu-latest"


def test_runs_on_takes_a_label_or_a_json_array_of_labels():
    """algo-factory needs [self-hosted, gh-runner-algo-factory, X64]; a plain label still works."""
    expr = DOC["jobs"]["gates"]["runs-on"]
    assert expr == "${{ startsWith(inputs.runs-on, '[') && fromJSON(inputs.runs-on) || inputs.runs-on }}"


def test_the_supply_chain_gate_gets_a_seeded_trivy_db():
    step = next(s for s in steps() if s.get("name", "").startswith("Seed the trivy"))
    assert "trivy image --download-db-only" in step["run"]
    assert "SC_TRIVY_CACHE_DIR=" in step["run"] and "GITHUB_ENV" in step["run"]
    names = [s.get("name", "") for s in steps()]
    assert names.index(step["name"]) > names.index("Install the tools of the matching gates")


def test_a_repo_can_name_its_node_version_file_instead_of_a_version():
    inputs = DOC[True]["workflow_call"]["inputs"]
    assert inputs["node-version-file"] == {"description": inputs["node-version-file"]["description"], "type": "string", "default": ""}
    setups = [s for s in steps() if s.get("uses", "").startswith("actions/setup-node")]
    by_file = [s for s in setups if "node-version-file" in s["with"]]
    by_version = [s for s in setups if "node-version" in s["with"]]
    assert len(by_file) == 1 and len(by_version) == 1
    assert by_file[0]["if"] == "inputs.node-version-file != ''" and by_version[0]["if"] == "inputs.node-version-file == ''"


def test_the_dependencies_step_installs_pnpm_and_yarn_lockfiles_from_the_lock():
    """Seen in the fleet survey: a pnpm or yarn repo had no node_modules, so the js, ts and core-logic gates exited 127."""
    script = deps_script()
    assert "corepack enable" in script
    assert "pnpm-lock.yaml" in script and "pnpm install --frozen-lockfile --ignore-scripts" in script
    assert "yarn.lock" in script and "yarn install --immutable --mode=skip-build" in script
    assert "yarn install --frozen-lockfile --ignore-scripts" in script


def test_a_pip_project_venv_still_sees_the_runners_pyyaml():
    """The logging, architecture and pods gates import yaml. A bare venv first on PATH hides the runner's copy."""
    assert "venv --system-site-packages" in deps_script()


def test_private_git_dependencies_clone_over_https_before_the_project_install():
    """Seen in the canary (nba-predictor): `uv sync` of a git+ssh dependency died with `Permission denied (publickey)`."""
    names = [s.get("name", "") for s in steps()]
    auth = next(s for s in steps() if s.get("uses", "").startswith("preston-bernstein/ci-workflows/.github/actions/dep-auth@"))
    assert names.index(auth["name"]) < names.index("Install the project dependencies")


# ---- 1.4.3: the gaps the canary repos hit. Every input has a default that keeps the old behavior.

def inputs():
    return DOC[True]["workflow_call"]["inputs"]


def step(name_start):
    return next(s for s in steps() if s.get("name", "").startswith(name_start))


def step_index(name_start):
    return steps().index(step(name_start))


def test_an_install_cache_never_lands_in_the_runners_small_home_dir():
    """backstage-portal: the pool runner's home dir holds 1 GiB; yarn's 1.5 GB global cache evicted the pod mid-install,
    and the job hung until GitHub lost the runner."""
    env = step("Install the project dependencies")["env"]
    for name in ("YARN_GLOBAL_FOLDER", "npm_config_cache", "UV_CACHE_DIR"):
        assert env[name].startswith("${{ runner.temp }}/"), name


def test_a_native_build_can_run_after_the_scripts_free_install():
    """agent-orchestrator: better-sqlite3 needs its build step, and the install runs with --ignore-scripts."""
    assert inputs()["rebuild-packages"]["default"] == ""
    install, rebuild = step("Install the project dependencies"), step("Rebuild native packages")
    assert "--ignore-scripts" in install["run"] and "--mode=skip-build" in install["run"]
    assert step_index("Install the project dependencies") < step_index("Rebuild native packages")
    assert rebuild["env"]["REBUILD_PACKAGES"] == "${{ inputs.rebuild-packages }}"
    assert "${{" not in rebuild["run"], "an input reaches the shell through env, never through the script text"
    assert "pnpm rebuild" in rebuild["run"] and "npm rebuild" in rebuild["run"] and "yarn rebuild" in rebuild["run"]


def test_the_rebuild_uses_the_same_pnpm_store_as_the_install():
    """pnpm refuses a rebuild from another store (ERR_PNPM_UNEXPECTED_STORE), as agent-orchestrator #30 showed."""
    install, rebuild = step("Install the project dependencies"), step("Rebuild native packages")
    assert rebuild["env"]["npm_config_store_dir"] == install["env"]["npm_config_store_dir"]


def test_a_rebuild_with_no_packages_does_nothing():
    assert step("Rebuild native packages")["if"] == "inputs.rebuild-packages != ''"


def test_git_lfs_files_and_submodules_come_with_the_checkout():
    """algo-factory has LFS parquet fixtures. pres-ber-blog's theme is a submodule."""
    assert inputs()["lfs"] == {"description": inputs()["lfs"]["description"], "type": "boolean", "default": False}
    assert inputs()["submodules"]["default"] == ""
    with_ = step("Checkout")["with"]
    assert with_["lfs"] == "${{ inputs.lfs }}"
    assert with_["submodules"] == "${{ inputs.submodules || 'false' }}"
    assert with_["persist-credentials"] is False


def test_a_repo_script_can_install_what_the_gates_need_after_the_dependencies():
    """pres-ber-blog needs hugo, and a repo with browser tests needs playwright browsers."""
    assert inputs()["setup-command"]["default"] == ""
    setup = step("Run the repo setup command")
    assert setup["if"] == "inputs.setup-command != ''"
    assert setup["env"]["SETUP_COMMAND"] == "${{ inputs.setup-command }}"
    assert "${{" not in setup["run"]
    assert step_index("Install the project dependencies") < step_index("Run the repo setup command") < step_index("Run every matching gate")


def test_an_install_command_replaces_the_built_in_lockfile_installs():
    """algo-factory installs a hash-locked test venv, which no built-in path can do."""
    assert inputs()["install-command"]["default"] == ""
    script = step("Install the project dependencies")["run"]
    assert "INSTALL_COMMAND" in script and "${{" not in script
    assert step("Install the project dependencies")["env"]["INSTALL_COMMAND"] == "${{ inputs.install-command }}"
    assert script.index('INSTALL_COMMAND') < script.index("npm ci"), "the override is checked before any built-in install"


def test_test_env_lines_reach_every_later_step_and_a_bad_line_fails_the_job():
    """algo-factory needs PYTEST_TEST_BUDGET_S, OPENBLAS_CORETYPE and PYTEST_ADDOPTS (-m "not audit")."""
    assert inputs()["test-env"]["default"] == ""
    env_step = step("Set the test environment")
    assert env_step["if"] == "inputs.test-env != ''"
    assert env_step["env"]["TEST_ENV"] == "${{ inputs.test-env }}"
    assert "GITHUB_ENV" in env_step["run"] and "${{" not in env_step["run"]
    assert step_index("Set the test environment") < step_index("Install the project dependencies")


def test_yarn_fetches_with_low_concurrency_so_a_4g_runner_slot_does_not_starve():
    """backstage-portal on the ci VM (MemoryMax 4G): the default 50 parallel downloads hit the cap, and yarn died with
    `The onCancel handler was attached after the promise settled`. A rerun passed with the memory peak at 4.29 GB."""
    assert step("Install the project dependencies")["env"]["YARN_NETWORK_CONCURRENCY"] == "8"


def test_go_is_downloaded_only_for_a_repo_that_has_go_code():
    """Go took 2.5 to 13 minutes to download, on repos that never run it."""
    step = next(s for s in steps() if s.get("uses", "").startswith("actions/setup-go"))
    assert step["if"] == "hashFiles('**/go.mod', '**/*.go') != ''"
