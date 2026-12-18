#!/usr/bin/env python3
"""Audit Dockerfiles and Compose files for the mistakes agents make most. Pack: docker.

    docker-check.py [ROOT]

Dockerfiles are read as text (standard library only). Compose files are normalized by the real
`docker compose config --format json --no-interpolate --no-env-resolution`, which needs the docker CLI but no daemon.
Exit 0 when clean, 1 with one line per problem, 127 when compose files exist and docker is missing.

Dockerfile checks: base image pinned by digest (not latest, not untagged); the final stage sets a non-root USER;
COPY not ADD; apt-get update and install in one RUN with --no-install-recommends; apk add --no-cache; no download
piped into a shell; no secret-looking ARG or ENV; a .dockerignore next to the Dockerfile.
Compose checks: image pinned by digest; a restart policy; a healthcheck; a memory limit; not privileged; no host
network or docker.sock mount; no literal secret in environment.

A run-once job needs no restart policy and no healthcheck: a service with `restart: "no"` (or none) that another
service waits for with `depends_on: {condition: service_completed_successfully}`. It still needs a memory limit and
the isolation rules (and its image's Dockerfile a non-root USER).

A finding is waived with a comment in a Dockerfile (`# docker-allow: unpinned <reason>` on the line before the FROM,
or `# docker-allow: root <reason>` anywhere), or with `x-docker-allow: [no-restart, no-healthcheck, no-limits,
unpinned, privileged, host-network, docker-sock]` on a Compose service.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from typing import NamedTuple
from pathlib import Path

SKIP_DIRS = {"node_modules", "vendor", "__pycache__", "dist", "build", "venv", "fixtures", "testdata"}
SECRET_NAME = re.compile(r"(PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|PRIVATE_?KEY|CREDENTIAL)", re.I)
# <name>.dockerignore is the BuildKit ignore file for <name>, not a Dockerfile.
DOCKERFILE_NAME = re.compile(r"^(?!.*\.dockerignore$)(Dockerfile(\..+)?|.+\.[Dd]ockerfile)$")
COMPOSE_NAME = re.compile(r"^(docker-compose|compose)([.-].+)?\.ya?ml$")
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")


def walk(root: Path):
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).parts
        if any(part.startswith(".") or part in SKIP_DIRS for part in rel[:-1]) or not p.is_file():
            continue
        yield p


def line(rule: str, where: str, what: str, hint: str) -> str:
    """One finding line for an agent: `<rule-id> <path>[:line] <what>; fix: <hint>`."""
    return f"{rule} {where} {what}; fix: {hint}"


def image_problem(image: str, allowed: bool) -> tuple[str, str] | None:
    if allowed:
        return None
    name = image.rsplit("/", 1)[-1]
    has_digest = bool(DIGEST.search(image))
    bare = DIGEST.sub("", image)
    tag = bare.rsplit(":", 1)[1] if ":" in bare.rsplit("/", 1)[-1] else None
    if tag == "latest":
        return f"image '{image}' uses the latest tag", "pin a version and a digest"
    if tag is None and not has_digest:
        return f"image '{image}' is untagged", "pin a version and a digest"
    if not has_digest:
        return f"image '{image}' is not pinned by digest", "add @sha256:... (Dependabot keeps it current)"
    return None


def instructions(text: str):
    """Yield (line_number, keyword, rest, allow_set) with continuation lines joined."""
    raw = text.splitlines()
    allow: set[str] = set()
    i = 0
    while i < len(raw):
        line = raw[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        if stripped.startswith("#"):
            m = re.search(r"docker-allow:\s*([\w-]+)", stripped)
            if m:
                allow.add(m.group(1))
            i += 1
            continue
        start = i
        joined = stripped
        while joined.endswith("\\") and i + 1 < len(raw):
            i += 1
            nxt = raw[i].strip()
            if nxt.startswith("#"):
                continue
            joined = joined[:-1].rstrip() + " " + nxt
        keyword, _, rest = joined.partition(" ")
        yield start + 1, keyword.upper(), rest.strip(), allow
        allow = set()
        i += 1


class _Instruction(NamedTuple):
    n: int
    kw: str
    rest: str
    allow: set[str]


class _DockerfileState:
    def __init__(self, rel: Path) -> None:
        self.rel = rel
        self.out: list[str] = []
        self.stages: set[str] = set()
        self.user: str | None = None
        self.saw_from = False

    def add(self, n: int, rule: str, *what_and_hint: str) -> None:
        self.out.append(line(rule, f"{self.rel}:{n}", *what_and_hint))


def _is_base_ref(st: _DockerfileState, image: str, toks: list[str]) -> bool:
    earlier = st.stages - {toks[2].lower() if len(toks) >= 3 else ""}
    return image.lower() == "scratch" or image.lower() in earlier or "$" in image


def _check_from(st: _DockerfileState, ins: _Instruction) -> None:
    st.saw_from = True
    toks = [t for t in ins.rest.split() if not t.startswith("--")]
    image = toks[0] if toks else ""
    if len(toks) >= 3 and toks[1].upper() == "AS":
        st.stages.add(toks[2].lower())
    st.user = None
    if _is_base_ref(st, image, toks):
        return
    problem = image_problem(image, "unpinned" in ins.allow)
    if problem:
        st.add(ins.n, "docker-pin-digest", *problem)


def _check_add(st: _DockerfileState, n: int, rest: str) -> None:
    src = rest.split()[0] if rest.split() else ""
    if not src.startswith(("http://", "https://")):
        st.add(n, "docker-layer-hygiene", "ADD of a local path", "use COPY (ADD also unpacks archives and fetches URLs)")


def _check_env(st: _DockerfileState, n: int, kw: str, rest: str) -> None:
    name = re.split(r"[=\s]", rest, maxsplit=1)[0]
    if SECRET_NAME.search(name):
        st.add(n, "docker-secrets", f"{kw} {name} looks like a secret and persists in the image history",
               "use RUN --mount=type=secret")


def _check_run(st: _DockerfileState, n: int, rest: str) -> None:
    if re.search(r"apt-get\s+update", rest) and not re.search(r"apt-get\s+(-\S+\s+)*install", rest):
        st.add(n, "docker-layer-hygiene", "apt-get update in its own RUN caches a stale index",
               "run it in the same RUN as apt-get install")
    if re.search(r"apt-get\s+(-\S+\s+)*install", rest) and "--no-install-recommends" not in rest:
        st.add(n, "docker-layer-hygiene", "apt-get install without --no-install-recommends pulls in extra packages",
               "add --no-install-recommends")
    if re.search(r"\bapk\s+add\b", rest) and "--no-cache" not in rest:
        st.add(n, "docker-layer-hygiene", "apk add without --no-cache keeps the package index in the layer", "add --no-cache")
    if re.search(r"(curl|wget)\b[^|;&]*\|\s*(sudo\s+)?(ba|z)?sh\b", rest):
        st.add(n, "docker-layer-hygiene", "RUN pipes a download into a shell", "download, verify a checksum, then run")


def _check_instruction(st: _DockerfileState, ins: _Instruction) -> None:
    n, kw, rest = ins.n, ins.kw, ins.rest
    if kw == "FROM":
        _check_from(st, ins)
    elif kw == "USER":
        st.user = rest.split()[0].split(":")[0] if rest.split() else None
    elif kw == "ADD":
        _check_add(st, n, rest)
    elif kw in {"ENV", "ARG"}:
        _check_env(st, n, kw, rest)
    elif kw == "RUN":
        _check_run(st, n, rest)


def check_dockerfile(path: Path, root: Path) -> list[str]:
    rel = path.relative_to(root)
    text = path.read_text()
    file_allow = set(re.findall(r"docker-allow:\s*([\w-]+)", text))
    st = _DockerfileState(rel)
    for item in instructions(text):
        _check_instruction(st, _Instruction(*item))
    out = st.out
    if st.saw_from and "root" not in file_allow and (st.user is None or st.user.lower() in {"root", "0"}):
        out.append(line("docker-non-root", rel, "the final stage runs as root", "add USER <non-root uid> (or `# docker-allow: root <reason>`)"))
    if not (path.parent / ".dockerignore").is_file() and not (path.parent / f"{path.name}.dockerignore").is_file():
        out.append(line("docker-dockerignore", rel, "no .dockerignore next to the Dockerfile",
                        "add one, so the build context leaves out .git, secrets and caches"))
    return out


def _compose_config(path: Path) -> subprocess.CompletedProcess:
    cmd = ["docker", "compose", "-f", str(path), "config", "--format", "json", "--no-interpolate", "--no-env-resolution"]
    return subprocess.run(cmd, capture_output=True, text=True)


def _compose_config_with_defaults(path: Path) -> subprocess.CompletedProcess:
    # `${VAR:-/some/path}:/mount` breaks --no-interpolate. Check a copy with the defaults filled in; the copy keeps every
    # other key (including x-docker-allow), which an interpolated `compose config` would drop.
    text = re.sub(r"\$\{[A-Za-z_]\w*:?-([^}$]*)\}", r"\1", path.read_text())
    tmp = path.with_name(".docker-check-" + path.name)
    try:
        tmp.write_text(text)
        return subprocess.run(["docker", "compose", "-f", str(tmp), "config", "--format", "json",
                               "--no-interpolate", "--no-env-resolution"], capture_output=True, text=True)
    finally:
        tmp.unlink(missing_ok=True)


def run_once_jobs(services: dict) -> set[str]:
    """Names of services that run once and exit: no restart, and another service waits for them to complete."""
    awaited = set()
    for svc in services.values():
        deps = svc.get("depends_on")
        if isinstance(deps, dict):
            awaited |= {name for name, dep in deps.items()
                        if isinstance(dep, dict) and dep.get("condition") == "service_completed_successfully"}
    return {name for name in awaited
            if name in services and (services[name].get("restart") or "no") == "no"}


def _service_policy(svc: dict, allow: set[str], job: bool) -> list[tuple[str, str, str]]:
    msgs: list[tuple[str, str, str]] = []
    if svc.get("image"):
        problem = image_problem(svc["image"], "unpinned" in allow)
        if problem:
            msgs.append(("docker-pin-digest", *problem))
    if svc.get("restart") in (None, "no", "") and "no-restart" not in allow and not job:
        msgs.append(("docker-compose-restart-healthcheck", "no restart policy",
                     "set restart: unless-stopped; a run-once job is a restart: \"no\" service that another waits for "
                     "with depends_on condition service_completed_successfully"))
    return msgs


def _healthcheck_missing(svc: dict, allow: set[str], job: bool) -> bool:
    hc = svc.get("healthcheck")
    return bool(not hc or hc.get("disable")) and "no-healthcheck" not in allow and not job


def _service_resources(svc: dict, allow: set[str], job: bool) -> list[tuple[str, str, str]]:
    msgs: list[tuple[str, str, str]] = []
    if _healthcheck_missing(svc, allow, job):
        msgs.append(("docker-compose-restart-healthcheck", "no healthcheck",
                     "add one, or x-docker-allow: [no-healthcheck] with a reason"))
    limits = ((svc.get("deploy") or {}).get("resources") or {}).get("limits") or {}
    if not (svc.get("mem_limit") or limits.get("memory")) and "no-limits" not in allow:
        msgs.append(("docker-compose-limits", "no memory limit", "set mem_limit, or x-docker-allow: [no-limits]"))
    return msgs


def _service_isolation(svc: dict, allow: set[str]) -> list[tuple[str, str, str]]:
    rule, msgs = "docker-compose-no-privileged", []
    if svc.get("privileged") in (True, "true") and "privileged" not in allow:
        msgs.append((rule, "privileged: true gives the container the host's devices and capabilities",
                     "drop it, or x-docker-allow: [privileged] with a reason"))
    if svc.get("network_mode") == "host" and "host-network" not in allow:
        msgs.append((rule, "network_mode: host removes network isolation", "use a published port, or x-docker-allow: [host-network]"))
    if "docker.sock" in json.dumps(svc.get("volumes") or []) and "docker-sock" not in allow:
        msgs.append((rule, "mounts docker.sock, which is root on the host", "drop the mount, or x-docker-allow: [docker-sock]"))
    return msgs


def _service_secrets(svc: dict) -> list[tuple[str, str, str]]:
    msgs: list[tuple[str, str, str]] = []
    env = svc.get("environment") or {}
    if isinstance(env, list):
        env = dict(e.split("=", 1) if "=" in e else (e, None) for e in env)
    for key, value in env.items():
        if SECRET_NAME.search(key) and not re.search(r"(_|^)FILE$|SECRETFILE$", key) and value not in (None, "") and not str(value).startswith("${"):
            msgs.append(("docker-secrets", f"literal secret in environment {key}", "reference ${VAR} or use Compose secrets"))
    return msgs


def check_compose(path: Path, root: Path) -> list[str]:
    rel = path.relative_to(root)
    res = _compose_config(path)
    if res.returncode != 0 and "too many colons" in res.stderr:
        res = _compose_config_with_defaults(path)
    if res.returncode != 0:
        why = res.stderr.strip().splitlines()[-1] if res.stderr.strip() else "error"
        return [line("docker-compose-valid", rel, f"not a valid Compose file: {why}", "run `docker compose config` and fix what it reports")]
    services = json.loads(res.stdout).get("services") or {}
    out: list[str] = []
    jobs = run_once_jobs(services)
    for name, svc in sorted(services.items()):
        allow = set(svc.get("x-docker-allow") or [])
        job = name in jobs
        msgs = (_service_policy(svc, allow, job) + _service_resources(svc, allow, job)
                + _service_isolation(svc, allow) + _service_secrets(svc))
        out += [line(rule, f"{rel}:{name}", what, hint) for rule, what, hint in msgs]
    return out


def _all_problems(dockerfiles: list[Path], composes: list[Path], root: Path) -> list[str]:
    problems: list[str] = []
    for f in dockerfiles:
        problems += check_dockerfile(f, root)
    for f in composes:
        problems += check_compose(f, root)
    return problems


def _find_files(root: Path) -> tuple[list[Path], list[Path]]:
    dockerfiles = [p for p in walk(root) if DOCKERFILE_NAME.match(p.name)]
    composes = [p for p in walk(root) if COMPOSE_NAME.match(p.name)]
    return dockerfiles, composes


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else ".").resolve()
    dockerfiles, composes = _find_files(root)
    if not dockerfiles and not composes:
        print("docker-check: no Dockerfiles or Compose files, nothing to check")
        return 0
    if composes and shutil.which("docker") is None:
        print("docker-check: missing tool: docker (needed to normalize Compose files)", file=sys.stderr)
        return 127
    problems = _all_problems(dockerfiles, composes, root)
    for p in problems:
        print(p)
    if not problems:
        print("docker-check: clean")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
