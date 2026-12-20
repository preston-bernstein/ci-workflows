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
    assert len(commands) == 4, "two steps seed the trivy DB and install the project's dependencies, between the two"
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
    assert DOC["jobs"]["gates"]["runs-on"] == "${{ inputs.runs-on }}"
    assert DOC[True]["workflow_call"]["inputs"]["runs-on"] == {"type": "string", "default": "ubuntu-latest"}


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
