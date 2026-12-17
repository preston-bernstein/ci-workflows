"""The published bundle in gates/: its checksums are true, its downloads retry, and it lists what it installs."""
import hashlib
import json
import re
from pathlib import Path

GATES = Path(__file__).resolve().parent.parent / "gates"
UNSUMMED = {"SHA256SUMS", "README.md"}


def test_sha256sums_lists_every_file_and_every_hash_is_true():
    listed = dict(line.split("  ", 1)[::-1] for line in (GATES / "SHA256SUMS").read_text().splitlines())
    files = {p.relative_to(GATES).as_posix() for p in GATES.rglob("*") if p.is_file()} - UNSUMMED
    assert set(listed) == files, "run publish_gates.py after any change in gates/"
    for name, digest in listed.items():
        assert hashlib.sha256((GATES / name).read_bytes()).hexdigest() == digest, name


def test_manifest_lists_the_published_pack_files():
    manifest = json.loads((GATES / "MANIFEST.json").read_text())
    assert re.fullmatch(r"\d+\.\d+\.\d+", manifest["version"])
    assert all((GATES / f).is_file() for f in manifest["files"])
    assert {"core", "writing", "docker", "github-actions", "shell"} <= set(manifest["packs"])


def test_every_curl_in_the_bundle_retries_and_sets_a_connect_timeout():
    scripts = [GATES / "gates.sh", GATES / "tools" / "install.sh"]
    lines = [ln for s in scripts for ln in s.read_text().splitlines() if "curl " in ln and not ln.lstrip().startswith("#")]
    assert len(lines) >= 2
    for ln in lines:
        for flag in ("--retry 3", "--retry-all-errors", "--connect-timeout 15"):
            assert flag in ln, ln


def test_every_binary_download_has_a_sha256_and_python_tools_are_hash_locked():
    text = (GATES / "tools" / "install.sh").read_text()
    versions = set(re.findall(r"^([A-Z]+)_VERSION=", text, re.M))
    hashes = {m for m in re.findall(r"^([A-Z]+)_SHA256=[0-9a-f]{64}$", text, re.M)}
    assert versions and versions == hashes
    assert "--require-hashes" in text and "npm ci" in text
    requirements = (GATES / "tools" / "requirements.txt").read_text()
    pins = re.findall(r"^[A-Za-z0-9_.-]+==\S+ \\$", requirements, re.M)
    hashed = re.findall(r"^[A-Za-z0-9_.-]+==\S+ \\\n\s+--hash=sha256:", requirements, re.M)
    assert pins and len(pins) == len(hashed)


def test_promtool_is_pinned_and_the_logging_gate_installs_it():
    text = (GATES / "tools" / "install.sh").read_text()
    assert re.search(r"^PROMTOOL_VERSION=\d+\.\d+\.\d+$", text, re.M)
    assert re.search(r"^PROMTOOL_SHA256=[0-9a-f]{64}$", text, re.M)
    assert re.search(r"^\s+logging\) echo promtool ;;$", text, re.M)


SHFMT_PY_FOR_SHFMT_3_15_0 = "4.3.0"  # shfmt-py 4.3.0 bundles shfmt 3.15.0, the version the copied-gate repos pin


def test_shfmt_pin_is_the_release_that_ships_shfmt_3_15_0_in_both_requirement_files():
    tools = GATES / "tools"
    pin = f"shfmt-py=={SHFMT_PY_FOR_SHFMT_3_15_0}"
    assert pin in (tools / "requirements.in").read_text().split()
    assert re.search(rf"^{re.escape(pin)} \\$", (tools / "requirements.txt").read_text(), re.M)
