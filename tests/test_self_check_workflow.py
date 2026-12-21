"""self-check.yml runs the gate scripts of this repo's own gates/ folder, one step for every gate the repo matches.

This repo cannot call its own published gates.yml: that would test the last release, not the change in the pull request.
So the check lives here: a pack that starts to match this repo with no step in self-check.yml fails this test.
"""
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
GATES = ROOT / "gates"
SELF_CHECK = ROOT / ".github/workflows/self-check.yml"


def matching_gates() -> list[str]:
    """The gate of each pack whose detect rule matches this repo, from the working tree's own packs.json."""
    out = subprocess.run([sys.executable, "-I", str(GATES / "core/match-packs.py"), str(GATES / "packs.json"), str(ROOT)],
                         capture_output=True, text=True, check=True).stdout
    return [line.split("\t")[1] for line in out.splitlines() if line.strip()]


def gate_script(gate: str) -> str:
    """The repo-relative path of the script gates.sh runs for a gate: GATE-validate.sh in any pack folder."""
    found = sorted(GATES.glob(f"*/{gate}-validate.sh"))
    assert found, f"the bundle has no {gate}-validate.sh"
    return found[0].relative_to(ROOT).as_posix()


def run_steps() -> str:
    jobs = yaml.safe_load(SELF_CHECK.read_text())["jobs"]
    return "\n".join(step["run"] for job in jobs.values() for step in job.get("steps", []) if "run" in step)


def test_every_matching_gate_has_a_step_that_runs_its_script():
    commands = run_steps()
    missing = [gate for gate in matching_gates() if gate_script(gate) not in commands]
    assert not missing, f"self-check.yml runs no script for the matching gate(s): {missing}"


def test_the_matching_list_is_not_empty():
    assert {"core", "git-workflow", "repo-governance", "supply-chain"} <= set(matching_gates())
