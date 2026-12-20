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


def test_it_installs_then_runs_the_matching_gates_with_no_way_to_pick_gates():
    commands = [s["run"] for s in steps() if "run" in s]
    assert commands == ["bash scripts/gates.sh install --matching", "bash scripts/gates.sh run --matching"]
    assert not {"gates", "skip", "exclude"} & set(DOC[True]["workflow_call"]["inputs"])


def test_every_action_is_pinned_to_a_full_sha_and_checkout_keeps_no_credentials():
    uses = [s for s in steps() if "uses" in s]
    assert uses and all(re.search(r"@[0-9a-f]{40}$", s["uses"]) for s in uses)
    checkout = next(s for s in uses if s["uses"].startswith("actions/checkout"))
    assert checkout["with"]["persist-credentials"] is False


def test_the_job_runs_where_the_caller_says():
    assert DOC["jobs"]["gates"]["runs-on"] == "${{ inputs.runs-on }}"
    assert DOC[True]["workflow_call"]["inputs"]["runs-on"] == {"type": "string", "default": "ubuntu-latest"}
