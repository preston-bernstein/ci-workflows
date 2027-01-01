"""Renovate is the only update bot, so no reusable workflow merges Dependabot pull requests."""
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github/workflows"


def test_there_is_no_dependabot_automerge_workflow():
    assert not (WORKFLOWS / "dependabot-automerge.yml").exists()
