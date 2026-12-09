"""The vault-token composite action: OIDC login to OpenBao, then a repo-scoped GitHub token in a file.

The script runs here against a fake GitHub OIDC endpoint and a fake OpenBao on loopback, so what it sends and writes is tested.
"""
import json
import os
import stat
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml

ACTION = Path(__file__).resolve().parent.parent / ".github/actions/vault-token"
TOKEN = "ghs_" + "V" * 36
JWT = "eyJ" + "J" * 30
CLIENT = "hvs." + "C" * 20


class Fake(BaseHTTPRequestHandler):
    log = []
    login_ok = True
    sealed = False

    def log_message(self, *a):
        pass

    def _send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        Fake.log.append(("GET", self.path, self.headers.get("Authorization"), self.headers.get("X-Vault-Token")))
        if self.path.startswith("/oidc"):
            return self._send(200, {"value": JWT}) if self.headers.get("Authorization") == "bearer reqtok" else self._send(401, {})
        if Fake.sealed:
            return self._send(503, {"errors": ["Vault is sealed"]})
        if self.path == "/v1/github/token/fashion-monitor" and self.headers.get("X-Vault-Token") == CLIENT:
            return self._send(200, {"data": {"token": TOKEN}})
        return self._send(403, {"errors": ["permission denied"]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Fake.log.append(("POST", self.path, body, None))
        if Fake.sealed:
            return self._send(503, {"errors": ["Vault is sealed"]})
        if self.path == "/v1/auth/jwt-github/login" and Fake.login_ok and body == {"role": "fashion-monitor", "jwt": JWT}:
            return self._send(200, {"auth": {"client_token": CLIENT}})
        return self._send(400, {"errors": ["claim mismatch"]})


@pytest.fixture
def server():
    Fake.log, Fake.login_ok, Fake.sealed = [], True, False
    srv = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % srv.server_port
    srv.shutdown()


def run(tmp_path, base, **opt):
    """opt: repo (owner/name), extra (more env), oidc (False = no id-token permission)."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "GITHUB_ACTION_PATH": str(ACTION),
           "GITHUB_REPOSITORY": opt.get("repo", "preston-bernstein/fashion-monitor"), "VT_ADDR": base}
    if opt.get("oidc", True):
        env["ACTIONS_ID_TOKEN_REQUEST_URL"] = base + "/oidc?x=1"
        env["ACTIONS_ID_TOKEN_REQUEST_TOKEN"] = "reqtok"
    env.update(opt.get("extra", {}))
    out = subprocess.run(["bash", str(ACTION / "vault-token.sh")], env=env, capture_output=True, text=True, timeout=60)
    return out, home / ".dep-token"


def test_login_uses_the_repo_name_as_role_and_writes_a_600_token_file(tmp_path, server):
    out, f = run(tmp_path, server)
    assert out.returncode == 0, out.stderr
    assert f.read_text().strip() == TOKEN
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert ("POST", "/v1/auth/jwt-github/login", {"role": "fashion-monitor", "jwt": JWT}, None) in Fake.log


def test_the_oidc_request_asks_for_the_vault_audience(tmp_path, server):
    run(tmp_path, server)
    assert any(p.startswith("/oidc?x=1&audience=https://bao.houseoflight.dev") for _, p, _, _ in Fake.log)


def test_all_three_secrets_are_masked_and_none_is_printed_otherwise(tmp_path, server):
    out, _ = run(tmp_path, server)
    for secret in (JWT, CLIENT, TOKEN):
        assert "::add-mask::" + secret in out.stdout
        assert out.stdout.replace("::add-mask::" + secret, "").count(secret) == 0 and secret not in out.stderr


def test_another_repo_cannot_get_this_repos_token(tmp_path, server):
    """The fake vault binds the role to fashion-monitor. A job from another repo logs in as its own name and is refused."""
    out, f = run(tmp_path, server, repo="preston-bernstein/other")
    assert out.returncode == 0 and "::warning::" in out.stdout and not f.exists()


def test_a_failed_login_fails_open_by_default_and_closed_when_strict(tmp_path, server):
    Fake.login_ok = False
    out, f = run(tmp_path, server)
    assert out.returncode == 0 and "::warning::vault-token: OpenBao login failed" in out.stdout and not f.exists()
    out, _ = run(tmp_path, server, extra={"VT_STRICT": "true"})
    assert out.returncode == 1


def test_a_sealed_vault_fails_open(tmp_path, server):
    Fake.sealed = True
    out, f = run(tmp_path, server)
    assert out.returncode == 0 and "::warning::" in out.stdout and not f.exists()


def test_without_id_token_permission_it_warns_and_goes_on(tmp_path, server):
    out, f = run(tmp_path, server, oidc=False)
    assert out.returncode == 0 and "id-token: write" in out.stdout and not f.exists()
    assert Fake.log == []


def test_an_existing_broker_token_is_kept_unless_overwrite(tmp_path, server):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".dep-token").write_text("broker")
    out, f = run(tmp_path, server)
    assert f.read_text() == "broker" and Fake.log == []
    out, f = run(tmp_path, server, extra={"VT_OVERWRITE": "true"})
    assert f.read_text().strip() == TOKEN


def test_a_token_with_odd_characters_is_refused(tmp_path, server, monkeypatch):
    monkeypatch.setattr("tests.test_vault_token.TOKEN", TOKEN, raising=False)
    bad = TOKEN + " ;rm"
    orig = Fake.do_GET

    def patched(self):
        if self.path.startswith("/v1/github/token/"):
            return self._send(200, {"data": {"token": bad}})
        return orig(self)

    monkeypatch.setattr(Fake, "do_GET", patched)
    out, f = run(tmp_path, server)
    assert "unexpected shape" in out.stdout and not f.exists()


def test_the_action_is_a_composite_that_passes_inputs_through_env_not_the_shell():
    doc = yaml.safe_load((ACTION / "action.yml").read_text())
    assert doc["runs"]["using"] == "composite"
    step = doc["runs"]["steps"][0]
    assert step["run"] == 'bash "$GITHUB_ACTION_PATH/vault-token.sh"'
    assert "${{" not in step["run"]
    assert set(doc["inputs"]) == {"out", "overwrite", "strict"}
    assert doc["inputs"]["strict"]["default"] == "false"


def test_the_pinned_certificate_is_the_vault_certificate_not_a_key():
    pem = (ACTION / "vault-ca.crt").read_text()
    assert "BEGIN CERTIFICATE" in pem and "PRIVATE KEY" not in pem
