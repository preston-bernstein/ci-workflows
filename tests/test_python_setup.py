"""python.yml sets Python up with uv, which works on GitHub's images and on the Debian self-hosted runner.

12-09: actions/setup-python has builds for Ubuntu, macOS and Windows only, so it failed on the ci VM runner, and six
repos copied an inline job instead of calling this workflow.
"""
from pathlib import Path

import yaml

WF = Path(__file__).resolve().parent.parent / ".github/workflows/python.yml"


def steps():
    doc = yaml.safe_load(WF.read_text())
    job = next(iter(doc["jobs"].values()))
    return job["steps"]


def test_setup_python_is_gone_and_uv_is_pinned_by_commit():
    uses = [s.get("uses", "") for s in steps()]
    assert not [u for u in uses if u.startswith("actions/setup-python")]
    uv = [u for u in uses if u.startswith("astral-sh/setup-uv@")]
    assert uv and len(uv[0].split("@")[1].split()[0]) == 40


def test_each_matrix_python_gets_a_seeded_venv_on_the_path():
    run = "\n".join(s.get("run", "") for s in steps())
    assert 'uv venv --seed --python "$PY"' in run
    assert '"$RUNNER_TEMP/venv/bin" >> "$GITHUB_PATH"' in run
    assert 'VIRTUAL_ENV=$RUNNER_TEMP/venv' in run
