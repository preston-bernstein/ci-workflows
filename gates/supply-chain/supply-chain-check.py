#!/usr/bin/env python3
"""Supply-chain checks for one git repo. Pack: supply-chain.

    supply-chain-check.py [--only STEP[,STEP]] [--today YYYY-MM-DD] [ROOT]

STEP is one of: secrets, cooldown, vulns, licenses. Default: all four. Nothing here needs the network.
Standard library only, plus the gitleaks and trivy binaries (the gate script checks they exist).

Prints one finding per line: `<rule-id> <where> <message>. Fix: <hint>`. A secret value is never printed.
Exit 0 clean, 1 findings, 2 not set up (not a git repo, or the trivy DB is missing or too old), 127 a tool is missing.

Rules:

  * sc-secrets: gitleaks over the tracked tree, then over the commits not yet on origin/<default branch>.
    Honors the repo's .gitleaks.toml and .gitleaksignore. A repo can add a rule the pack ships with
    `GITLEAKS_TEMPLATES=public-ipv4` in .supply-chain-config (templates/gitleaks-<name>.toml), so it carries no copy of it.

  * sc-cooldown-uv: a repo with a uv.lock sets `exclude-newer` (pyproject [tool.uv] or uv.toml) to a 7 day
    relative duration or longer, or to a date at least 7 days old.

  * sc-cooldown-updater: the Renovate config sets minimumReleaseAge of 7 days or more, or extends a trusted preset
    (SC_TRUSTED_PRESETS, default `github>preston-bernstein/ci-workflows`, which sets it; the preset is not read, it
    is not offline). Every dependabot.yml update entry sets cooldown default-days of 7 or more.

  * sc-vulns: trivy offline against a seeded DB: no fixable HIGH or CRITICAL vulnerability in any lockfile.

  * sc-licenses: every package in package-lock.json has a license on the allow-list. A package the lockfile has no license field
    for is read from `.license-manifest.json` (supply-chain-licenses.py npm reads its node_modules copy and LICENSE file). uv.lock and yarn.lock carry no
    license data, nor do pnpm-lock.yaml or go.sum, so they are read through `.license-manifest.json` beside the
    lockfile (made by supply-chain-licenses.py from the installed packages or module cache). The gate checks the
    manifest against the lockfile, so a package added, removed or bumped without regenerating it is a finding
    ("stale"), and an unknown or disallowed license fails as it does for npm. Any other lockfile with no license data
    (Cargo.lock and the like) is a finding too. A package the lockfile marks dev-only (npm `dev: true`; for the other
    lockfiles, a package no runtime dependency reaches, found by supply-chain-scope.py and recorded in the manifest's
    `dev` list) may also carry LGPL-2.1 or LGPL-3.0, because license duties attach on distribution and a dev tool is
    never shipped. GPL and AGPL stay rejected even for dev, and a runtime package keeps the plain allow-list.

  * sc-waivers-need-reason: a line in `.supply-chain-allow` with no `# reason`.

Waivers go in `.supply-chain-allow`, one per line: `<rule-id> <key-glob> # <reason>`. The key is the file path for
sc-secrets and sc-cooldown-*, the vulnerability id for sc-vulns, the package name (or the lockfile path) for
sc-licenses.
"""
from __future__ import annotations

import argparse
import datetime
import fnmatch
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import namedtuple
from pathlib import Path

MIN_COOLDOWN_DAYS = 7
MAX_DB_AGE_DAYS = 14
LEAK_EXIT = 42
RUNNER_DB_DIR = "/var/lib/trivy-db"
ALLOW_FILE = ".supply-chain-allow"
CONFIG_FILE = ".supply-chain-config"
DISTRIBUTIONS = ("shipped", "service", "private")
DEFAULT_PRESETS = "github>preston-bernstein/ci-workflows"
LICENSES = frozenset({
    "MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "MPL-2.0", "Python-2.0", "0BSD", "Unlicense",
    "CC0-1.0", "MIT-0", "BlueOak-1.0.0", "CC-BY-3.0", "CC-BY-4.0", "Zlib", "PSF-2.0", "MIT-CMU", "CNRI-Python",
})
# Weak copyleft: allowed only for a dev-only package. GPL and AGPL are never on a list.
DEV_ONLY_LICENSES = frozenset({
    "LGPL-2.1", "LGPL-2.1-only", "LGPL-2.1+", "LGPL-2.1-or-later", "LGPL-3.0", "LGPL-3.0-only", "LGPL-3.0+", "LGPL-3.0-or-later",
})
# Strong copyleft: allowed only when DISTRIBUTION=private (the code is never distributed and nobody else reaches it over a network).
PRIVATE_ONLY_LICENSES = frozenset({
    "LGPL-2.0", "LGPL-2.0-only", "LGPL-2.0+", "LGPL-2.0-or-later",
    "GPL-2.0", "GPL-2.0-only", "GPL-2.0+", "GPL-2.0-or-later", "GPL-3.0", "GPL-3.0-only", "GPL-3.0+", "GPL-3.0-or-later",
    "AGPL-3.0", "AGPL-3.0-only", "AGPL-3.0+", "AGPL-3.0-or-later",
})
NO_LICENSE_LOCKS = ("uv.lock", "poetry.lock", "yarn.lock", "pnpm-lock.yaml", "go.sum", "Cargo.lock", "Pipfile.lock")
# Locks read through a license manifest, each with the argument of supply-chain-licenses.py that writes it.
MANIFEST_KINDS = {"uv.lock": "uv", "yarn.lock": "yarn", "pnpm-lock.yaml": "pnpm", "go.sum": "go"}
MANIFEST_LOCKS = tuple(MANIFEST_KINDS)
MANIFEST_FILE = ".license-manifest.json"
EMPTY_LICENSE = "NONE"      # a package that ships no code: nothing to license (see supply-chain-licenses.py)
MANIFESTS = (
    "go.mod", "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "pyproject.toml", "uv.lock",
    "requirements*.txt", "Dockerfile", "Dockerfile.*", "*.Dockerfile", "compose.y*ml", "docker-compose*.y*ml",
    "Cargo.toml",
)
RENOVATE_FILES = ("renovate.json", "renovate.json5", ".renovaterc", ".renovaterc.json", ".github/renovate.json")
SKIP_DIRS = "**/node_modules,**/.venv,**/.git"

Finding = namedtuple("Finding", "rule key where message fix")


class ToolMissing(Exception):
    """A required binary is not on PATH (exit 127)."""


class NotSetUp(Exception):
    """The gate cannot run here (exit 2)."""


def load_sibling(file_name: str, purpose: str):
    """A helper script that sits next to this one, loaded as a module."""
    path = Path(__file__).resolve().parent / file_name
    if not path.is_file():
        raise NotSetUp(f"{file_name} not found next to supply-chain-check.py (copy it from the pack templates): {purpose}")
    spec = importlib.util.spec_from_file_location(file_name.removesuffix(".py").replace("-", "_"), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_scope():
    return load_sibling("supply-chain-scope.py", "it knows which locked packages are dev-only")


def render(finding: Finding) -> str:
    return f"{finding.rule} {finding.where} {finding.message}; fix: {finding.fix}"


# ---- repo files

def run(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    if shutil.which(cmd[0]) is None:
        raise ToolMissing(cmd[0])
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)


def repo_files(root: Path) -> list[str]:
    out = run(["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"])
    if out.returncode != 0:
        raise NotSetUp(f"{root} is not a git repo")
    names = [n for n in out.stdout.split("\0") if n]
    return sorted(n for n in names if (root / n).is_file() or (root / n).is_symlink())


def matching(files: list[str], patterns: tuple[str, ...]) -> list[str]:
    return [f for f in files if any(fnmatch.fnmatch(os.path.basename(f), p) for p in patterns)]


def read_text(root: Path, rel: str) -> str:
    return (root / rel).read_text(encoding="utf-8", errors="replace")


# ---- waivers

def load_waivers(root: Path) -> tuple[list[tuple[str, str]], list[Finding]]:
    path = root / ALLOW_FILE
    if not path.is_file():
        return [], []
    waivers, bad = [], []
    for number, raw in enumerate(path.read_text().splitlines(), 1):
        line, _, reason = raw.partition("#")
        parts = line.split()
        if not parts:
            continue
        if len(parts) != 2 or not reason.strip():
            bad.append(Finding("sc-waivers-need-reason", ALLOW_FILE, f"{ALLOW_FILE}:{number}",
                               f"waiver '{line.strip()}' needs `<rule-id> <key-glob> # <reason>`",
                               "add a specific reason after #, or delete the line"))
            continue
        waivers.append((parts[0], parts[1]))
    return waivers, bad


def is_waived(finding: Finding, waivers: list[tuple[str, str]]) -> bool:
    return any(rule == finding.rule and fnmatch.fnmatch(finding.key, glob) for rule, glob in waivers)


# ---- sc-secrets

def default_branch_ref(root: Path) -> str:
    head = run(["git", "-C", str(root), "symbolic-ref", "-q", "refs/remotes/origin/HEAD"])
    candidates = [head.stdout.strip().replace("refs/remotes/", "")] + ["origin/main", "origin/master"]
    for ref in candidates:
        if ref and run(["git", "-C", str(root), "rev-parse", "-q", "--verify", ref]).returncode == 0:
            return ref
    return ""


def gitleaks_config():
    return load_sibling("supply-chain-gitleaks.py", "the rules the pack ships and a repo opts into")


def gitleaks_flags(root: Path, report: Path) -> list[str]:
    flags = ["--redact", "--no-banner", "--log-level", "error", "--exit-code", str(LEAK_EXIT),
             "--report-format", "json", "--report-path", str(report)]
    config = gitleaks_config().effective_config(root / ".gitleaks.toml", gitleaks_config().wanted(root), report.parent)
    if config is not None:
        flags += ["--config", str(config)]
    if (root / ".gitleaksignore").is_file():
        flags += ["--gitleaks-ignore-path", str(root / ".gitleaksignore")]
    return flags


def gitleaks_leaks(args: list[str], root: Path, work: Path, cwd: Path) -> list[dict]:
    report = work / "report.json"
    out = run(["gitleaks", *args, *gitleaks_flags(root, report)], cwd=cwd)
    if out.returncode not in (0, LEAK_EXIT):
        raise NotSetUp(f"gitleaks failed (exit {out.returncode}): {out.stderr.strip()[-300:]}")
    if not report.is_file() or not report.read_text().strip():
        return []
    return json.loads(report.read_text())


def export_tree(root: Path, files: list[str], dest: Path) -> None:
    for rel in files:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel, target, follow_symlinks=False)


def leak_finding(leak: dict, scope: str) -> Finding:
    commit = f" in commit {leak['Commit'][:10]}" if leak.get("Commit") else ""
    return Finding("sc-secrets", leak["File"], f"{leak['File']}:{leak['StartLine']}",
                   f"{scope}: rule {leak['RuleID']} matched{commit} (value not shown)",
                   "remove it and rotate the credential; a false positive goes in .gitleaks.toml [allowlist]")


def check_secrets(root: Path, files: list[str]) -> list[Finding]:
    found = [Finding("sc-secrets", CONFIG_FILE, CONFIG_FILE, f"GITLEAKS_TEMPLATES names {name}, which the pack does not ship",
                     f"use a name from the pack templates (gitleaks-<name>.toml), such as public-ipv4, in {CONFIG_FILE}")
             for name in gitleaks_config().unknown(gitleaks_config().wanted(root))]
    with tempfile.TemporaryDirectory(prefix="sc-secrets-") as tmp:
        work = Path(tmp)
        tree = work / "tree"
        tree.mkdir()
        export_tree(root, files, tree)
        found += [leak_finding(x, "tree") for x in gitleaks_leaks(["dir", "."], root, work, tree)]
        base = default_branch_ref(root)
        opts = f"{base}..HEAD" if base else "HEAD"
        has_head = run(["git", "-C", str(root), "rev-parse", "-q", "--verify", "HEAD"]).returncode == 0
        if has_head:
            leaks = gitleaks_leaks(["git", str(root), "--log-opts", opts], root, work, root)
            found += [leak_finding(x, "commits") for x in leaks]
    return found


# ---- sc-cooldown-uv

DURATION = re.compile(r"^(\d+(?:\.\d+)?)\s*(second|minute|hour|day|week|month|year)s?$", re.I)
ISO_DURATION = re.compile(r"^P(?:(\d+)W)?(?:(\d+)D)?$", re.I)
UNIT_DAYS = {"second": 1 / 86400, "minute": 1 / 1440, "hour": 1 / 24, "day": 1, "week": 7, "month": 30, "year": 365}


def duration_days(value: str) -> float | None:
    """Length of a uv `exclude-newer` value in days (a relative duration), or None when it is not one."""
    text = value.strip()
    friendly = DURATION.match(text)
    if friendly:
        return float(friendly.group(1)) * UNIT_DAYS[friendly.group(2).lower()]
    iso = ISO_DURATION.match(text)
    if iso and any(iso.groups()):
        return int(iso.group(1) or 0) * 7 + int(iso.group(2) or 0)
    return None


def cutoff_age_days(value: str, today: datetime.date) -> float | None:
    """Age in days of an absolute `exclude-newer` timestamp, or None when it is not a date."""
    try:
        when = datetime.date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None
    return float((today - when).days)


def exclude_newer_in(text: str, in_uv_table: bool) -> str | None:
    """The `exclude-newer` value in a pyproject.toml ([tool.uv] table) or a uv.toml (whole file)."""
    inside = not in_uv_table
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("["):
            inside = line == "[tool.uv]" if in_uv_table else True
        match = re.match(r"""exclude-newer\s*=\s*["']([^"']+)["']""", line)
        if inside and match:
            return match.group(1)
    return None


def uv_config_files(folder: str) -> list[tuple[Path, bool]]:
    """Candidate uv config files: the project's own, then the repo root's. True means the file needs a [tool.uv] table."""
    return [(Path(base) / name, in_table) for base in (folder, "") for name, in_table in (("pyproject.toml", True), ("uv.toml", False))]


def uv_cooldown_value(root: Path, folder: str) -> str | None:
    """The exclude-newer value that applies to a uv project in `folder` (its own files, then the repo root's)."""
    for path, in_table in uv_config_files(folder):
        value = exclude_newer_in(read_text(root, str(path)), in_table) if (root / path).is_file() else None
        if value:
            return value
    return None


def cooldown_problem(value: str | None, today: datetime.date) -> str:
    if value is None:
        return "no exclude-newer is set"
    days = duration_days(value)
    if days is None:
        days = cutoff_age_days(value, today)
    if days is None:
        return f"exclude-newer = {value!r} is not a duration or a date"
    if days < MIN_COOLDOWN_DAYS:
        return f"exclude-newer = {value!r} is under {MIN_COOLDOWN_DAYS} days"
    return ""


def check_cooldown_uv(root: Path, files: list[str], today: datetime.date) -> list[Finding]:
    found = []
    for lock in matching(files, ("uv.lock",)):
        folder = os.path.dirname(lock)
        problem = cooldown_problem(uv_cooldown_value(root, folder), today)
        if problem:
            found.append(Finding("sc-cooldown-uv", lock, lock, f"{problem} for this uv project",
                                 f'add exclude-newer = "{MIN_COOLDOWN_DAYS} days" under [tool.uv] in pyproject.toml'))
    return found


# ---- sc-cooldown-updater

def strip_json5(text: str) -> str:
    text = re.sub(r"(?m)^\s*//.*$", "", text)
    return re.sub(r",(\s*[}\]])", r"\1", text)


def release_age_days(value) -> float | None:
    if not isinstance(value, str):
        return None
    match = re.match(r"^\s*(\d+)\s*(minute|hour|day|week|month|year)s?\s*$", value, re.I)
    return int(match.group(1)) * UNIT_DAYS[match.group(2).lower()] if match else None


def renovate_age_ok(config: dict) -> bool:
    top = release_age_days(config.get("minimumReleaseAge"))
    if top is not None and top >= MIN_COOLDOWN_DAYS:
        return True
    for rule in config.get("packageRules") or []:
        age = release_age_days(rule.get("minimumReleaseAge"))
        catch_all = not any(k.startswith("match") for k in rule) or rule.get("matchPackageNames") == ["*"]
        if catch_all and age is not None and age >= MIN_COOLDOWN_DAYS:
            return True
    return False


def renovate_problem(root: Path, rel: str) -> str:
    try:
        config = json.loads(strip_json5(read_text(root, rel)))
    except ValueError:
        return f"{rel} is not valid JSON, so the cooldown cannot be read"
    presets = os.environ.get("SC_TRUSTED_PRESETS", DEFAULT_PRESETS).split(",")
    if renovate_age_ok(config) or any(p in presets for p in config.get("extends") or []):
        return ""
    return f"{rel} has no minimumReleaseAge of {MIN_COOLDOWN_DAYS} days or more"


def check_renovate(root: Path, files: list[str]) -> list[Finding]:
    if not matching(files, MANIFESTS):
        return []
    configs = [f for f in files if f in RENOVATE_FILES]
    if not configs:
        return [Finding("sc-cooldown-updater", "renovate.json", "renovate.json",
                        "the repo has dependencies but no Renovate config",
                        'add renovate.json with { "minimumReleaseAge": "7 days" }')]
    problem = renovate_problem(root, configs[0])
    if not problem:
        return []
    return [Finding("sc-cooldown-updater", configs[0], configs[0], problem,
                    'set "minimumReleaseAge": "7 days" or extend the shared preset')]


def check_dependabot(root: Path, files: list[str]) -> list[Finding]:
    found = []
    for rel in [f for f in files if f in (".github/dependabot.yml", ".github/dependabot.yaml")]:
        blocks = re.split(r"(?m)^\s*-\s+package-ecosystem:\s*", read_text(root, rel))[1:]
        for block in blocks:
            name = block.split()[0].strip("\"'") if block.split() else "?"
            days = re.search(r"cooldown:\s*\n(?:\s+[\w-]+:.*\n)*?\s+default-days:\s*(\d+)", block)
            if not days or int(days.group(1)) < MIN_COOLDOWN_DAYS:
                found.append(Finding("sc-cooldown-updater", rel, rel,
                                     f"dependabot ecosystem {name} has no cooldown default-days of {MIN_COOLDOWN_DAYS} or more",
                                     f"add cooldown: default-days: {MIN_COOLDOWN_DAYS} to that update entry"))
    return found


def check_cooldown(root: Path, files: list[str], today: datetime.date) -> list[Finding]:
    return check_cooldown_uv(root, files, today) + check_renovate(root, files) + check_dependabot(root, files)


# ---- sc-vulns

def db_cache_dir() -> Path:
    """SC_TRIVY_CACHE_DIR, TRIVY_CACHE_DIR, the runner's mount (the gate sandbox clears the environment), then ~/.cache/trivy."""
    chosen = os.environ.get("SC_TRIVY_CACHE_DIR") or os.environ.get("TRIVY_CACHE_DIR")
    if chosen:
        return Path(chosen)
    runner_mount = Path(os.environ.get("SC_RUNNER_DB_DIR", RUNNER_DB_DIR))
    return runner_mount if (runner_mount / "db" / "trivy.db").is_file() else Path.home() / ".cache" / "trivy"


def require_fresh_db(cache: Path, now: datetime.datetime) -> None:
    meta = cache / "db" / "metadata.json"
    if not (meta.is_file() and (cache / "db" / "trivy.db").is_file()):
        raise NotSetUp(f"no trivy vulnerability DB in {cache} (the refresh CronJob seeds it; set SC_TRIVY_CACHE_DIR)")
    stamp = json.loads(meta.read_text()).get("DownloadedAt", "")[:19]
    try:
        age = now - datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        raise NotSetUp(f"{meta} has no DownloadedAt, so the DB age is unknown") from None
    if age.days > MAX_DB_AGE_DAYS:
        raise NotSetUp(f"the trivy DB in {cache} is {age.days} days old (limit {MAX_DB_AGE_DAYS}); the refresh CronJob has stalled")


def trivy_vulns(root: Path, cache: Path) -> list[dict]:
    with tempfile.TemporaryDirectory(prefix="sc-trivy-") as tmp:
        cmd = ["trivy", "fs", "--cache-dir", str(cache), "--cache-backend", "memory", "--skip-db-update",
               "--skip-java-db-update", "--skip-version-check", "--offline-scan", "--scanners", "vuln",
               "--severity", "HIGH,CRITICAL", "--ignore-unfixed", "--no-progress", "--quiet", "--ignorefile",
               os.devnull, "--skip-dirs", SKIP_DIRS, "--format", "json", "--output", f"{tmp}/out.json", str(root)]
        out = run(cmd)
        if out.returncode != 0:
            raise NotSetUp(f"trivy failed (exit {out.returncode}): {out.stderr.strip()[-300:]}")
        return json.loads(Path(tmp, "out.json").read_text()).get("Results") or []


def vuln_finding(target: str, vuln: dict) -> Finding:
    fixed = vuln.get("FixedVersion", "?")
    return Finding("sc-vulns", vuln["VulnerabilityID"], target,
                   f"{vuln['PkgName']} {vuln.get('InstalledVersion', '?')} has {vuln['VulnerabilityID']} ({vuln['Severity']})",
                   f"upgrade {vuln['PkgName']} to {fixed.split(',')[0].strip()}")


def check_vulns(root: Path, now: datetime.datetime) -> list[Finding]:
    cache = db_cache_dir()
    require_fresh_db(cache, now)
    return [vuln_finding(res["Target"], v) for res in trivy_vulns(root, cache) for v in res.get("Vulnerabilities") or []]


# ---- sc-licenses

def extra_licenses(mode: str, dev_only: bool) -> frozenset:
    """Licenses allowed beyond the allow-list: weak copyleft for a dev-only package or a service, all copyleft when private."""
    if mode == "private":
        return DEV_ONLY_LICENSES | PRIVATE_ONLY_LICENSES
    return DEV_ONLY_LICENSES if dev_only or mode == "service" else frozenset()


def disallowed_note(expression: str, extra: frozenset) -> str:
    """What to add to a not-on-the-list message so a developer sees the dev-only and service rules when one is the way out."""
    if PRIVATE_ONLY_LICENSES <= extra:
        return ""
    if extra:
        return " (weak copyleft LGPL is allowed here; GPL and AGPL never are)"
    if license_ok(expression, DEV_ONLY_LICENSES):
        return (" (LGPL is allowed only for a dev-only package, or in a repo that is never distributed: "
                f"DISTRIBUTION=service in {CONFIG_FILE})")
    return ""


def license_ok(expression: str, extra: frozenset = frozenset()) -> bool:
    """True when an SPDX expression is allowed: every AND part needs one allowed OR choice. `extra` adds licenses (see extra_licenses)."""
    allowed = LICENSES | extra
    text = expression.replace("(", " ").replace(")", " ")
    for part in re.split(r"\s+AND\s+", text.strip(), flags=re.I):
        choices = [c.strip() for c in re.split(r"\s+OR\s+", part, flags=re.I)]
        if not any(c in allowed for c in choices):
            return False
    return bool(text.strip())


def package_name(path: str) -> str:
    return path.rsplit("node_modules/", 1)[-1]


def npm_license_of(meta: dict, name: str, read_by_tool: dict[str, str] | None) -> str:
    """The license of a package-lock.json entry: its own field, else what the manifest tool read (`name@version`), else ""."""
    lic = meta.get("license")
    lic = lic.get("type") if isinstance(lic, dict) else lic
    if lic:
        return lic if isinstance(lic, str) else ""
    read = (read_by_tool or {}).get(f"{name}@{meta.get('version')}", "")
    return "" if read == "UNKNOWN" else read


def npm_license_findings(lock: str, packages: dict, read_by_tool: dict[str, str] | None = None, mode: str = "shipped") -> list[Finding]:
    """read_by_tool: `name@version` -> license from `.license-manifest.json`, for the packages the lockfile has no license field for."""
    found = []
    for path, meta in sorted(packages.items()):
        if not path or meta.get("link"):
            continue
        name, extra = package_name(path), extra_licenses(mode, meta.get("dev") is True)
        lic = npm_license_of(meta, name, read_by_tool)
        if not lic:
            found.append(Finding("sc-licenses", name, lock, f"{name} has no license in the lockfile",
                                 f"install the dependencies and run supply-chain-licenses.py npm, or allow {name} in {ALLOW_FILE} with a reason"))
        elif not license_ok(lic, extra):
            found.append(Finding("sc-licenses", name, lock, f"{name} is licensed {lic}, which is not on the allow-list{disallowed_note(lic, extra)}",
                                 f"replace {name}, or allow it in {ALLOW_FILE} with a reason"))
    return found


# A lockfile holds name and version for each package and no license; these readers list (name, version) pairs.

def normalize_py_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def uv_lock_packages(text: str) -> set[str]:
    """`name@version` for each package of a uv.lock, minus the project itself (editable or virtual source)."""
    found: set[str] = set()
    for block in re.split(r"^\[\[package\]\]\s*$", text, flags=re.M)[1:]:
        name = re.search(r'^name = "([^"]+)"', block, re.M)
        version = re.search(r'^version = "([^"]+)"', block, re.M)
        source = re.search(r"^source = (.*)$", block, re.M)
        if name and version and not (source and re.search(r"\b(editable|virtual)\b", source.group(1))):
            found.add(f"{normalize_py_name(name.group(1))}@{version.group(1)}")
    return found


def yarn_entry_name(header: str) -> str:
    spec = header.rstrip(":").split(",")[0].strip().strip('"')
    return spec[: spec.index("@", 1)] if "@" in spec[1:] else spec    # the first "@" after a scope: ranges such as npm:x@1 hold more


LOCAL_YARN_SOURCE = re.compile(r"@(?:workspace|link|portal):")      # the project's own packages: no license to read


def yarn_lock_packages(text: str) -> set[str]:
    """`name@version` for each entry of a yarn.lock (classic or berry), minus the project's own workspace and link packages."""
    found: set[str] = set()
    for entry in re.split(r"\n(?=\S)", text):
        header = entry.split("\n", 1)[0]
        version = re.search(r'^\s+version:?\s+"?([^"\s]+)"?\s*$', entry, re.M)
        if not header.endswith(":") or header.startswith(("#", "__metadata")) or not version or LOCAL_YARN_SOURCE.search(entry):
            continue
        found.add(f"{yarn_entry_name(header)}@{version.group(1)}")
    return found


def pnpm_lock_packages(text: str) -> set[str]:
    """`name@version` for each entry under `packages:` of a pnpm-lock.yaml (v6 and later), minus peer suffixes; last YAML document only (pnpm 12 puts its own first)."""
    found: set[str] = set()
    project = [doc for doc in re.split(r"^---[ \t]*$", text, flags=re.M) if doc.strip()]
    section = re.search(r"^packages:\s*$(.*?)(?=^\S|\Z)", project[-1] if project else "", re.M | re.S)
    for line in (section.group(1) if section else "").splitlines():
        entry = re.match(r"^  ['\"]?/?([^'\"\s]+?)['\"]?:\s*(?:\{.*)?$", line)
        if not entry:
            continue
        spec = re.sub(r"\(.*$", "", entry.group(1))
        if "@" in spec[1:]:
            found.add(f"{spec[: spec.rindex('@')]}@{spec[spec.rindex('@') + 1:]}")
    return found


def go_sum_packages(text: str) -> set[str]:
    """`module@version` for each module of a go.sum that has a source hash (the `/go.mod` lines alone are not read)."""
    found: set[str] = set()
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 3 and not parts[1].endswith("/go.mod"):
            found.add(f"{parts[0]}@{parts[1]}")
    return found


LOCK_READERS = {"uv.lock": uv_lock_packages, "yarn.lock": yarn_lock_packages, "pnpm-lock.yaml": pnpm_lock_packages, "go.sum": go_sum_packages}


def manifest_path(lock: str) -> str:
    return os.path.join(os.path.dirname(lock), MANIFEST_FILE)


def load_manifest(root: Path, lock: str) -> dict | None:
    """The manifest's package map for this lockfile, or None when it is missing or not a valid manifest."""
    try:
        data = json.loads(read_text(root, manifest_path(lock)))
    except (OSError, ValueError):
        return None
    packages = data.get("packages") if isinstance(data, dict) else None
    ok = isinstance(packages, dict) and all(isinstance(v, str) for v in packages.values())
    return packages if ok else None


def stale_finding(lock: str, locked: set[str], listed: set[str]) -> Finding | None:
    if locked == listed:
        return None
    missing, extra = sorted(locked - listed), sorted(listed - locked)
    detail = "; ".join(p for p in (f"not in the manifest: {', '.join(missing[:5])}" if missing else "",
                                   f"no longer locked: {', '.join(extra[:5])}" if extra else "") if p)
    more = len(missing) + len(extra) - min(len(missing), 5) - min(len(extra), 5)
    return Finding("sc-licenses", lock, lock, f"{manifest_path(lock)} is stale ({detail}{f'; and {more} more' if more else ''})",
                   f"install the dependencies, then run supply-chain-licenses.py {MANIFEST_KINDS[os.path.basename(lock)]}")


def manifest_license_findings(lock: str, packages: dict[str, str], dev_only: set[str] = frozenset(), mode: str = "shipped") -> list[Finding]:
    found = []
    for key, lic in sorted(packages.items()):
        name = key.rsplit("@", 1)[0]
        if lic.strip() in ("", "UNKNOWN"):
            found.append(Finding("sc-licenses", name, lock, f"{key} has no known license in {manifest_path(lock)}",
                                 f"check the package's license, then allow {name} in {ALLOW_FILE} with a reason"))
        elif not license_ok(lic, extra_licenses(mode, key in dev_only)):
            found.append(Finding("sc-licenses", name, lock, f"{key} is licensed {lic}, which is not on the allow-list{disallowed_note(lic, extra_licenses(mode, key in dev_only))}",
                                 f"replace {name}, or allow it in {ALLOW_FILE} with a reason"))
    return found


def load_manifest_list(root: Path, lock: str, key: str) -> set[str] | None:
    """A list of package keys the manifest records under `key` (`dev`, `empty`), or None when it has none."""
    try:
        listed = json.loads(read_text(root, manifest_path(lock))).get(key)
    except (OSError, ValueError, AttributeError):
        return None
    return set(listed) if isinstance(listed, list) and all(isinstance(k, str) for k in listed) else None


def load_manifest_dev(root: Path, lock: str) -> set[str] | None:
    """The manifest's `dev` list (keys of the dev-only packages), or None when the manifest has none (schema 1: every package is runtime)."""
    return load_manifest_list(root, lock, "dev")


def without_empty_packages(packages: dict[str, str], empty: set[str]) -> dict[str, str]:
    """The packages that still need a license: a `NONE` only counts when the manifest also lists the key under `empty` (a package with no code)."""
    return {key: lic for key, lic in packages.items() if not (lic == EMPTY_LICENSE and key in empty)}


def dev_flag_findings(root: Path, lock: str, recorded: set[str], locked: set[str]) -> tuple[set[str], list[Finding]]:
    """The dev-only keys to trust: the lockfile's own answer. A manifest that records a different list is stale."""
    actual = load_scope().dev_only(root / lock) & locked
    if recorded == actual:
        return actual, []
    wrong = sorted(recorded ^ actual)
    detail = ", ".join(wrong[:5]) + (f"; and {len(wrong) - 5} more" if len(wrong) > 5 else "")
    return actual, [Finding("sc-licenses", lock, lock, f"{manifest_path(lock)} lists the wrong dev-only packages ({detail})",
                            f"install the dependencies, then run supply-chain-licenses.py {MANIFEST_KINDS[os.path.basename(lock)]}")]


def distribution_findings(root: Path, lock: str, mode: str) -> list[Finding]:
    """A manifest that records a mode (`distribution`) must record the mode in force; one with no mode is older and is not compared."""
    try:
        recorded = json.loads(read_text(root, manifest_path(lock))).get("distribution")
    except (OSError, ValueError, AttributeError):
        return []
    if recorded in (None, mode):
        return []
    return [Finding("sc-licenses", lock, lock, f"{manifest_path(lock)} is stale (distribution is {recorded}, {CONFIG_FILE} says {mode})",
                    f"run supply-chain-licenses.py {MANIFEST_KINDS[os.path.basename(lock)]} again")]


def manifest_findings(root: Path, lock: str, mode: str = "shipped") -> list[Finding]:
    packages = load_manifest(root, lock)
    if packages is None:
        tool = f"supply-chain-licenses.py {MANIFEST_KINDS[os.path.basename(lock)]}"
        return [Finding("sc-licenses", lock, lock, f"{lock} carries no license data, so its licenses are unknown, and {manifest_path(lock)} is missing or invalid",
                        f"install the dependencies and run {tool}, or allow {lock} in {ALLOW_FILE} with a reason")]
    stale = stale_finding(lock, LOCK_READERS[os.path.basename(lock)](read_text(root, lock)), set(packages))
    recorded = load_manifest_dev(root, lock)
    dev_only, wrong = (set(), []) if recorded is None else dev_flag_findings(root, lock, recorded, set(packages))
    return ([stale] if stale else []) + wrong + distribution_findings(root, lock, mode) + manifest_license_findings(lock, without_empty_packages(packages, load_manifest_list(root, lock, "empty") or set()), dev_only, mode)


def read_distribution(root: Path) -> tuple[str, list[Finding]]:
    """DISTRIBUTION from `.supply-chain-config` (KEY=VALUE lines): shipped (default), service or private. A bad value is a finding and counts as shipped."""
    try:
        text = read_text(root, CONFIG_FILE)
    except OSError:
        return "shipped", []
    values = [line.split("=", 1)[1].strip() for line in text.splitlines() if re.match(r"\s*DISTRIBUTION\s*=", line)]
    mode = values[-1] if values else "shipped"
    if mode in DISTRIBUTIONS:
        return mode, []
    return "shipped", [Finding("sc-licenses", CONFIG_FILE, CONFIG_FILE, f"DISTRIBUTION={mode} is not one of {', '.join(DISTRIBUTIONS)}",
                               f"set DISTRIBUTION=shipped, DISTRIBUTION=service if the repo is never distributed, or DISTRIBUTION=private if nobody else reaches it over a network either, in {CONFIG_FILE}")]


def check_licenses(root: Path, files: list[str]) -> list[Finding]:
    mode, found = read_distribution(root)
    sys.stderr.write(f"supply-chain-check: licenses checked with DISTRIBUTION={mode}\n")
    for lock in matching(files, ("package-lock.json",)):
        try:
            packages = json.loads(read_text(root, lock)).get("packages") or {}
        except ValueError:
            found.append(Finding("sc-licenses", lock, lock, "the lockfile is not valid JSON", "regenerate it with npm install"))
            continue
        found += npm_license_findings(lock, packages, load_manifest(root, lock), mode)
    for lock in matching(files, MANIFEST_LOCKS):
        found += manifest_findings(root, lock, mode)
    for lock in matching(files, tuple(n for n in NO_LICENSE_LOCKS if n not in MANIFEST_LOCKS)):
        found.append(Finding("sc-licenses", lock, lock, "this lockfile carries no license data, so its licenses are unknown",
                             f"review the dependency licenses and allow {lock} in {ALLOW_FILE} with a reason"))
    return found


# ---- driver

STEPS = ("secrets", "cooldown", "vulns", "licenses")


def run_steps(root: Path, steps: list[str], today: datetime.date) -> list[Finding]:
    files = repo_files(root)
    found: list[Finding] = []
    if "cooldown" in steps:
        found += check_cooldown(root, files, today)
    if "licenses" in steps:
        found += check_licenses(root, files)
    if "vulns" in steps:
        found += check_vulns(root, datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None))
    if "secrets" in steps:
        found += check_secrets(root, files)
    return found


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", nargs="?", default=".")
    parser.add_argument("--only", default=",".join(STEPS))
    parser.add_argument("--today", default=datetime.date.today().isoformat())
    return parser.parse_args(argv)


def gate_exit_code(root: Path, steps: list[str], today: datetime.date) -> int:
    try:
        found = run_steps(root, steps, today)
    except ToolMissing as err:
        sys.stderr.write(f"supply-chain-check: missing tool: {err} (the gate never skips a step)\n")
        return 127
    except NotSetUp as err:
        sys.stderr.write(f"supply-chain-check: not set up: {err}\n")
        return 2
    waivers, bad = load_waivers(root)
    found = [f for f in found if not is_waived(f, waivers)] + bad
    for finding in found:
        sys.stdout.write(render(finding) + "\n")
    return 1 if found else 0


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    steps = [s for s in args.only.split(",") if s]
    unknown = [s for s in steps if s not in STEPS]
    if unknown:
        sys.stderr.write(f"supply-chain-check: unknown step {unknown[0]} (use {', '.join(STEPS)})\n")
        return 2
    return gate_exit_code(Path(args.root).resolve(), steps, datetime.date.fromisoformat(args.today))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
