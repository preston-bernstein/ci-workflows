"""Every gate in gates/ still fails on the violation it exists to catch, and passes on a clean repo.

Each case builds a tiny git repo, runs the bundle's real gate script on it and checks the exit code. A gate whose tool is
not installed is skipped here; CI installs every tool (gates/tools/install.sh), so nothing is skipped there."""
import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

GATES = Path(__file__).resolve().parent.parent / "gates"
SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"      # actions/checkout v7.0.1, as pinned in the workflows here

CLEAN = {
    "README.md": "# Demo\n\nThis repo holds a small demo.\n",
    "demo.sh": "#!/usr/bin/env bash\nset -euo pipefail\necho hello\n",
    "demo.py": "def add(a, b):\n    return a + b\n",
    "Dockerfile": textwrap.dedent("""\
        FROM alpine:3.20@sha256:1e42bbe2508154c9126d48c2b8a75420c3544343bf86fd041fb7527e017a4b4a
        RUN adduser -D -u 10001 app
        USER 10001
        HEALTHCHECK CMD ["true"]
        CMD ["true"]
        """),
    ".dockerignore": ".git\n",
    ".github/dependabot.yml": textwrap.dedent("""\
        version: 2
        updates:
          - package-ecosystem: github-actions
            directory: /
            schedule:
              interval: weekly
            cooldown:
              default-days: 7
        """),
    ".github/workflows/ci.yml": textwrap.dedent(f"""\
        name: CI
        on:
          push:
            branches: [main]
        permissions:
          contents: read
        jobs:
          test:
            runs-on: ubuntu-latest
            timeout-minutes: 5
            steps:
              - uses: actions/checkout@{SHA} # v7.0.1
                with:
                  persist-credentials: false
              - run: echo ok
        """),
    "go.mod": "module example.com/demo\n\ngo 1.24\n",
    "main.go": 'package main\n\nimport "fmt"\n\nfunc main() {\n\tfmt.Println("hi")\n}\n',
}

LONG_FUNCTION = "def f(x):\n" + "".join(f"    if x == {i}:\n        return {i}\n" for i in range(14)) + "    return 0\n"

# gate, tools it needs, the one violation (path -> new text), env for the run, and the words the failure must print
CASES = {
    "core: function over the complexity limit": ("core", ["python3", "lizard", "jscpd"], {"demo.py": LONG_FUNCTION}, {}, "a function is too complex"),
    "core: grab-bag file name": ("core", ["python3", "lizard", "jscpd"], {"utils.py": "X = 1\n"}, {}, "grab-bag file name"),
    "docker: unpinned latest base image": ("docker", ["python3", "hadolint", "trivy"], {"Dockerfile": "FROM alpine:latest\nUSER 10001\nCMD [\"true\"]\n"}, {}, "uses the latest tag"),
    "docker: final stage runs as root": ("docker", ["python3", "hadolint", "trivy"], {"Dockerfile": CLEAN["Dockerfile"].replace("USER 10001\n", "")}, {}, "runs as root"),
    "gha: action not pinned to a SHA": ("gha", ["python3", "actionlint", "zizmor"], {".github/workflows/ci.yml": CLEAN[".github/workflows/ci.yml"].replace(f"@{SHA} # v7.0.1", "@v4")}, {}, "not pinned to a full commit SHA"),
    "gha: checkout keeps credentials": ("gha", ["python3", "actionlint", "zizmor"], {".github/workflows/ci.yml": CLEAN[".github/workflows/ci.yml"].replace("persist-credentials: false", "fetch-depth: 1")}, {}, "persist-credentials: false"),
    "shell: no strict mode": ("shell", ["python3", "shellcheck", "shfmt"], {"demo.sh": "#!/usr/bin/env bash\necho hello\n"}, {}, "strict mode"),
    "shell: unquoted variable": ("shell", ["python3", "shellcheck", "shfmt"], {"demo.sh": "#!/usr/bin/env bash\nset -euo pipefail\nrm -rf $1\n"}, {}, "SC2086"),
    "writing: banned filler word": ("writing", ["vale"], {"README.md": "# Demo\n\nWe leverage a robust and seamless tool.\n"}, {"WRITING_ALL": "1"}, "leverage"),
    "logging: bare print in service code": ("logging", ["python3"], {"service/app.py": "def run():\n    print('started')\n"}, {}, "bare print()"),
    "go: file that is not gofmt-formatted": ("go", ["go", "gofmt", "golangci-lint"], {"main.go": 'package main\nimport "fmt"\nfunc main() {fmt.Println("hi")}\n'}, {}, "not gofmt-formatted"),
}
GATE_COMMAND = {"logging": ["python3", "-I", str(GATES / "logging" / "logging-check.py"), "."]}


def gate_script(gate):
    """The gate script sits in its pack folder: gates/<pack>/<gate>-validate.sh."""
    return next(GATES.glob(f"*/{gate}-validate.sh"))


def build(tmp_path, overrides):
    for rel, text in {**CLEAN, **overrides}.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    for cmd in (["init", "-q"], ["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"],
                ["update-ref", "refs/remotes/origin/main", "HEAD"]):  # the test-strength step compares against origin/<default>
        subprocess.run(["git", *cmd], cwd=tmp_path, check=True, capture_output=True)


def run_gate(tmp_path, gate, env):
    cmd = GATE_COMMAND.get(gate) or ["bash", str(gate_script(gate))]
    return subprocess.run(cmd, cwd=tmp_path, capture_output=True, text=True, env={**os.environ, **env})


def need(tools):
    missing = [t for t in tools if not shutil.which(t)]
    if missing:
        pytest.skip(f"tool not installed: {', '.join(missing)}")


@pytest.mark.parametrize("name", CASES)
def test_the_violation_fails_the_gate(tmp_path, name):
    gate, tools, violation, env, expected = CASES[name]
    need(tools)
    build(tmp_path, violation)
    result = run_gate(tmp_path, gate, env)
    shown = result.stdout + result.stderr
    assert result.returncode != 0, f"{gate} passed on: {name}\n{shown}"
    assert expected in shown, f"{gate} failed, but not for the reason under test ({expected!r})\n{shown}"


@pytest.mark.parametrize("gate", sorted({c[0] for c in CASES.values()}))
def test_the_clean_repo_passes_the_gate(tmp_path, gate):
    tools = next(c[1] for c in CASES.values() if c[0] == gate)
    need(tools)
    build(tmp_path, {})
    env = next(c[3] for c in CASES.values() if c[0] == gate)
    result = run_gate(tmp_path, gate, env)
    assert result.returncode == 0, f"{gate} failed on a clean repo\n{result.stdout}{result.stderr}"
