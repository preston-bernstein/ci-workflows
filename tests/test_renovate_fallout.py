"""12-29: Node 25 stopped shipping corepack, ubuntu-26.04 outran actionlint, and Renovate edited files in gates/ that
publish_gates.py owns."""
import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github/workflows"


def steps(name, job):
    return yaml.safe_load((WORKFLOWS / name).read_text())["jobs"][job]["steps"]


def test_corepack_comes_from_the_bundle_lock_before_anything_enables_it():
    runs = [s.get("run", "") for s in steps("gates.yml", "gates")]
    installs = [i for i, r in enumerate(runs) if "command -v corepack" in r and "tools/corepack/package-lock.json" in r and "npm ci" in r]
    enables = [i for i, r in enumerate(runs) if "corepack enable" in r]
    assert installs and enables and installs[0] < min(enables)
    lock = json.loads((ROOT / "gates/tools/corepack/package-lock.json").read_text())
    assert lock["packages"]["node_modules/corepack"]["integrity"].startswith("sha512-")


def test_the_workflow_lint_accepts_the_ubuntu_26_labels_github_serves():
    script = next(s["run"] for s in steps("actions-lint.yml", "lint") if s.get("name") == "actionlint")
    assert "-ignore" in script and r"ubuntu-26\.04(-arm)?" in script


def test_renovate_leaves_the_published_bundle_alone():
    assert "gates/**" in json.loads((ROOT / "renovate.json").read_text())["ignorePaths"]
