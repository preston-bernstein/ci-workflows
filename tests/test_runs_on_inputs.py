"""Every reusable check workflow takes a runs-on input, so a private repo can run it on its self-hosted runner.

dependabot-automerge is left out on purpose: it waits up to 50 minutes for other checks, which would hold a runner.
"""
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github/workflows"


@pytest.mark.parametrize("name", ["actions-lint", "python", "node", "shell", "go"])
def test_every_job_runs_where_the_caller_says(name):
    doc = yaml.safe_load((WORKFLOWS / f"{name}.yml").read_text())
    inputs = doc[True]["workflow_call"]["inputs"]
    assert inputs["runs-on"] == {"type": "string", "default": "ubuntu-latest"}
    for job_name, job in doc["jobs"].items():
        assert job["runs-on"] == "${{ inputs.runs-on }}", job_name
