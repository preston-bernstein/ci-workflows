"""The reusable risk tier workflow: publishes the git-workflow tier of a pull request as the `risk-tier` status.

Its shell step runs here against a real repo and the real tier script, with a fake `curl`.
"""
import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github/workflows/risk-tier.yml"
VALIDATOR = ROOT / "gates/git-workflow/git-workflow-validate.sh"


def doc():
    return yaml.safe_load(WORKFLOW.read_text())


def job():
    return doc()["jobs"]["risk-tier"]


def git(cwd, *args):
    base = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.hooksPath=/dev/null"]
    return subprocess.run([*base, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, files):
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "chore: change")
    return git(repo, "rev-parse", "HEAD")


def run_step(tmp_path, change):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-qb", "main")
    base = commit(repo, {
        ".github/risk-zones.yaml": 'high:\n  - "infra/**"\nmedium:\n  - "lib/**"\n',
        "infra/a": "1", "lib/a": "1", "docs/a": "1",
        "scripts/gates.sh": f'printf %s "{VALIDATOR}"\n',
    })
    git(repo, "update-ref", "refs/remotes/origin/main", base)
    head = commit(repo, change)
    git(repo, "checkout", "-q", "--detach", base)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "curl.log"
    (bin_dir / "curl").write_text(f'#!/bin/sh\ncat >/dev/null\nprintf "%s\\n" "$@" > "{log}"\n')
    (bin_dir / "curl").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "GH_TOKEN": "t", "HEAD_SHA": head,
           "REPO": "o/r", "API_URL": "https://api.example"}
    script = job()["steps"][-1]["run"]
    done = subprocess.run(["bash", "-c", script], cwd=repo, env=env, capture_output=True, text=True)
    args = log.read_text().splitlines() if log.exists() else []
    return done, head, args


@pytest.mark.parametrize("path,tier", [("infra/a", "high"), ("lib/a", "medium"), ("docs/a", "low")])
def test_the_status_names_the_tier_of_the_changed_files(tmp_path, path, tier):
    done, head, args = run_step(tmp_path, {path: "2"})
    assert done.returncode == 0, done.stderr
    assert f"https://api.example/repos/o/r/statuses/{head}" in args
    body = json.loads(args[args.index("--data") + 1])
    assert body == {"state": "success", "context": "risk-tier", "description": f"tier={tier}"}


def test_the_pull_request_cannot_lower_its_own_tier(tmp_path):
    change = {"infra/a": "2", "scripts/gates.sh": "echo low\n", ".github/risk-zones.yaml": 'high:\n  - "docs/**"\n'}
    done, _, args = run_step(tmp_path, change)
    assert done.returncode == 0, done.stderr
    assert json.loads(args[args.index("--data") + 1])["description"] == "tier=high"


def test_it_checks_out_the_base_so_the_head_cannot_supply_the_script():
    checkout = job()["steps"][0]
    assert checkout["with"]["ref"] == "${{ github.event.pull_request.base.sha }}"
    assert checkout["with"]["fetch-depth"] == 0 and checkout["with"]["persist-credentials"] is False


def test_permissions_are_the_least_that_can_set_a_status():
    assert set(doc()[True]) == {"workflow_call"}
    assert doc()["permissions"] == {}
    assert job()["permissions"] == {"contents": "read", "statuses": "write"}
