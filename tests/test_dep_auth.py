"""The dep-auth composite action: it turns the runner's read-only dependency token into git config.

The action's shell script runs here with a throwaway HOME, so what it writes is tested by running it.
"""
import os
import subprocess
from pathlib import Path

import yaml

ACTION = Path(__file__).resolve().parent.parent / ".github/actions/dep-auth"
TOKEN = "ghs_" + "T" * 36


def run(tmp_path, token=None, mode=0o600):
    home = tmp_path / "home"
    home.mkdir()
    gh_env = tmp_path / "ghenv"
    gh_env.write_text("")
    if token is not None:
        f = home / ".dep-token"
        f.write_text(token)
        f.chmod(mode)
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "GITHUB_ENV": str(gh_env), "GIT_CONFIG_NOSYSTEM": "1"}
    out = subprocess.run(["bash", str(ACTION / "dep-auth.sh")], env=env, capture_output=True, text=True, timeout=30)
    return out, home, gh_env


def rewrite(home, url):
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1"}
    out = subprocess.run(["git", "ls-remote", "--get-url", url], env=env, capture_output=True, text=True)
    return out.stdout.strip()


def test_the_token_rewrites_every_github_ssh_url_form_to_https(tmp_path):
    out, home, _ = run(tmp_path, TOKEN)
    assert out.returncode == 0, out.stderr
    base = "https://x-access-token:%s@github.com/" % TOKEN
    assert rewrite(home, "ssh://git@github.com/o/r.git") == base + "o/r.git"
    assert rewrite(home, "git@github.com:o/r.git") == base + "o/r.git"
    assert rewrite(home, "https://github.com/o/r.git") == base + "o/r.git"


def test_the_token_is_masked_and_never_printed_otherwise(tmp_path):
    out, _, _ = run(tmp_path, TOKEN)
    assert "::add-mask::" + TOKEN in out.stdout
    assert out.stdout.replace("::add-mask::" + TOKEN, "").count(TOKEN) == 0 and TOKEN not in out.stderr


def test_the_token_never_goes_into_the_environment_file(tmp_path):
    _, _, gh_env = run(tmp_path, TOKEN)
    assert TOKEN not in gh_env.read_text()


def test_with_no_token_public_ssh_urls_still_go_over_anonymous_https(tmp_path):
    out, home, _ = run(tmp_path)
    assert out.returncode == 0, out.stderr
    assert rewrite(home, "git@github.com:o/r.git") == "https://github.com/o/r.git"
    assert "no dependency token" in out.stdout


def test_a_token_file_open_to_others_is_refused(tmp_path):
    out, home, _ = run(tmp_path, TOKEN, mode=0o644)
    assert out.returncode == 1 and TOKEN not in out.stdout + out.stderr
    assert not (home / ".gitconfig").exists()


def test_a_token_with_odd_characters_is_refused(tmp_path):
    out, home, _ = run(tmp_path, "abc@evil.example/x")
    assert out.returncode == 1 and not (home / ".gitconfig").exists()


def test_the_action_is_a_composite_with_no_inputs_that_run_in_a_script():
    doc = yaml.safe_load((ACTION / "action.yml").read_text())
    assert doc["runs"]["using"] == "composite"
    assert "inputs" not in doc
    assert "${{" not in " ".join(str(s.get("run", "")) for s in doc["runs"]["steps"])


def test_python_node_and_go_workflows_run_dep_auth_pinned_by_sha():
    import re
    for name in ("python", "node", "go"):
        text = (ACTION.parent.parent / "workflows" / (name + ".yml")).read_text()
        assert re.search(r"ci-workflows/\.github/actions/dep-auth@[0-9a-f]{40} # dep-auth-v", text), name


def test_a_long_token_with_dots_and_hyphens_is_accepted(tmp_path):
    long_token = "ghs_" + "aB3-_." * 60
    out, home, _ = run(tmp_path, long_token)
    assert out.returncode == 0, out.stderr
    assert rewrite(home, "git@github.com:o/r.git") == "https://x-access-token:%s@github.com/o/r.git" % long_token
