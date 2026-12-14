#!/usr/bin/env python3
"""Check agent definitions against the lethal trifecta and for secret access, offline. Pack: agent-safety.

    agent-safety-check.py [ROOT]

Standard library only. Reads `git ls-files`, so untracked and ignored files are never judged. Prints one finding per
line as `<rule-id> <subject> <message>; <fix hint>`. Exit 0 clean (or no agent definitions), 1 findings, 2 not a git
repo or the map file is missing.

Rules:

  * as-trifecta: no agent holds all three legs at once: private data (secret env, files outside the workspace, vault
    and database tools), untrusted input (web fetch, issue, PR or mail bodies) and external send (network egress,
    posting, a push to a remote). Agents are OpenCode agent files and opencode.json, Claude Code settings and
    subagents, and n8n workflows that call a model. What each tool gives is the data in agent-safety-map.json. A tool
    the map does not know counts as all three legs.

  * as-secrets-denied: an agent that can read files denies the secret paths (.env, keys, .ssh, credentials, vault
    token), can run no shell command that prints files or env, and is passed no secret env var.

  * as-sandbox: where the repo declares how agents run, the declaration is tight: a bwrap argv unshares net, pid and
    the env; a systemd unit that runs an agent has NoNewPrivileges, ProtectSystem=strict, PrivateTmp and an egress
    control; a Compose agent service has no-new-privileges and none of privileged, host network or docker.sock; an
    env allowlist for children names no secret.

  * as-waivers-need-reason: `.agent-safety-allow` lines are `<rule> <glob> # <reason>`. A trifecta waiver also names
    the compensating control: `# <reason>; control: <control>`. Anything less is a finding and waives nothing.
    `.agent-safety-config` classifies a tool the shared map does not know; each entry needs a `why`.

as-no-secrets-in-repo is the supply-chain pack's sc-secrets (gitleaks). It is not repeated here.
"""
from __future__ import annotations

import fnmatch
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
MAP_FILE = HERE / "agent-safety-map.json"
ALLOW_FILE = ".agent-safety-allow"
REPO_MAP_FILE = ".agent-safety-config"
LEGS = ("private", "untrusted", "external")
LEG_TITLES = {"private": "private data", "untrusted": "untrusted input", "external": "external send"}
ALLOW_LINE = re.compile(r"^(\S+)\s+(\S+)\s*(?:#\s*(.*))?$")
OPENCODE_AGENT = re.compile(r"(^|/)\.?opencode/agents?/[^/]+\.md$")
OPENCODE_CONFIG = re.compile(r"(^|/)opencode\.jsonc?$")
CLAUDE_AGENT = re.compile(r"(^|/)\.claude/agents/[^/]+\.md$")
CLAUDE_SETTINGS = re.compile(r"(^|/)\.claude/settings(\.local)?\.json$")
COMPOSE_FILE = re.compile(r"(^|/)(docker-)?compose[^/]*\.ya?ml$")
SCANNED_SUFFIXES = (".py", ".sh", ".bash", ".service", ".yml", ".yaml")


class Finding(NamedTuple):
    rule: str
    subject: str
    message: str
    hint: str

    def line(self) -> str:
        return f"{self.rule} {self.subject} {self.message}; fix: {self.hint}"


class Agent(NamedTuple):
    subject: str           # path, or path#name when a file holds several agents
    kind: str              # opencode, claude, n8n
    legs: dict             # leg -> list of reasons
    secret_gaps: list      # one message per way the agent can reach a secret


class Repo(NamedTuple):
    root: Path
    files: list
    map: dict
    extra_tools: dict      # tool key glob -> legs, from .agent-safety-config


def tracked_files(root: Path) -> list[str] | None:
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    return [n for n in out.stdout.decode("utf-8", "replace").split("\0") if n]


def read_text(root: Path, rel: str) -> str:
    try:
        return (root / rel).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def read_json(root: Path, rel: str) -> dict | None:
    try:
        value = json.loads(re.sub(r"^\s*//.*$", "", read_text(root, rel), flags=re.M))
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


# ---------------------------------------------------------------- front matter and path globs

def unquote(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


def split_key(line: str) -> tuple[str, str]:
    """`key: value` or `"quoted key": value`, with the value left raw."""
    if line[:1] in "\"'":
        end = line.find(line[0], 1)
        return line[1:end], line[end + 1:].lstrip()[1:].strip()
    key, _, value = line.partition(":")
    return key.strip(), value.strip()


def front_matter(text: str) -> dict:
    """The nested key/value block between the first two `---` lines. No lists, no flow style."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    root: dict = {}
    stack = [(-1, root)]
    for raw in lines[1:]:
        if raw.strip() == "---":
            break
        body = raw.split(" #")[0].rstrip()
        if not body.strip() or body.lstrip().startswith("#"):
            continue
        indent = len(body) - len(body.lstrip())
        while stack[-1][0] >= indent:
            stack.pop()
        key, value = split_key(body.strip())
        if value:
            stack[-1][1][key] = unquote(value)
        else:
            stack[-1][1][key] = child = {}
            stack.append((indent, child))
    return root


def path_variants(path: str) -> list[str]:
    parts = path.strip("/").split("/")
    return ["/".join(parts[i:]) for i in range(len(parts))]


def glob_matches(pattern: str, path: str) -> bool:
    pat = re.sub(r"^(\./|~/|//|/)", "", pattern)
    if pat.endswith("/**"):
        pat = pat[:-3] + "/*"
    cands = [pat, pat[3:] if pat.startswith("**/") else pat]
    return any(fnmatch.fnmatchcase(v, c) for c in cands for v in path_variants(path))


# ---------------------------------------------------------------- legs

def empty_legs() -> dict:
    return {leg: [] for leg in LEGS}


def add_legs(legs: dict, given, why: str) -> None:
    for leg in given:
        if why not in legs[leg]:
            legs[leg].append(why)


def extra_legs(repo: Repo, key: str) -> list | None:
    for pattern, legs in repo.extra_tools.items():
        if fnmatch.fnmatchcase(key, pattern):
            return legs
    return None


def unknown_tool_legs(repo: Repo, tool: str, fallback: list) -> tuple[list, str]:
    declared = extra_legs(repo, tool)
    if declared is None:
        return fallback, f"tool {tool} is not in the map"
    return declared, f"tool {tool} is declared in {REPO_MAP_FILE}"


def bash_command_legs(table: dict, command: str) -> list:
    """Legs of one bash permission key. The longest known command prefix wins; a wildcard head or an unknown word is risky."""
    words = []
    for word in command.split():
        if "*" in word or "?" in word:
            break
        words.append(word)
    for size in range(len(words), 0, -1):
        legs = table["command_legs"].get(" ".join(words[:size]))
        if legs is not None:
            return legs
    return list(LEGS)


def bash_arbitrary(table: dict, command: str) -> bool:
    words = command.split()
    return not words or "*" in words[0] or words[0].split("/")[-1] in table["arbitrary_code"]


def bash_legs(table: dict, command: str) -> tuple[list, str]:
    if bash_arbitrary(table, command):
        return list(LEGS), f"bash `{command}` runs any code"
    return bash_command_legs(table, command), f"bash `{command}`"


# ---------------------------------------------------------------- OpenCode

def permission_block(fm: dict) -> dict:
    """The permission map: the legacy `tools:` booleans, then `permission:` on top."""
    tools = fm.get("tools") if isinstance(fm.get("tools"), dict) else {}
    merged = {k: ("allow" if str(v).lower() == "true" else "deny") for k, v in tools.items()}
    perm = fm.get("permission")
    if isinstance(perm, str):
        return {"*": perm}
    merged.update(perm if isinstance(perm, dict) else {})
    return merged


def allowed_patterns(entry) -> list[str]:
    if isinstance(entry, str):
        return ["*"] if entry == "allow" else []
    if isinstance(entry, dict):
        return [p for p, action in entry.items() if action == "allow"]
    return []


def effective_entry(perm: dict, tool: str, spec: dict):
    """A tool that is not named takes the `*` rule; without one, OpenCode allows it, except the two that ask."""
    if tool in perm:
        return perm[tool]
    return perm.get("*", "ask" if tool in spec["default_ask"] else "allow")


def action_for(entry, path: str) -> str:
    """The last matching pattern wins. A plain string covers every path."""
    if isinstance(entry, str):
        return entry
    action = "allow"
    for pattern, verdict in (entry or {}).items():
        if pattern == "*" or glob_matches(pattern, path):
            action = verdict
    return action


def opencode_legs(perm: dict, repo: Repo) -> dict:
    spec = repo.map["opencode"]
    legs = empty_legs()
    for tool in dict.fromkeys(spec["known_tools"] + [k for k in perm if k != "*"]):
        patterns = allowed_patterns(effective_entry(perm, tool, spec))
        if not patterns:
            continue
        if tool == "bash":
            for pattern in patterns:
                given, why = bash_legs(repo.map["bash"], pattern)
                add_legs(legs, given, why)
        elif tool in spec["known_tools"]:
            add_legs(legs, spec["tool_legs"].get(tool, []), f"{tool} is allowed")
        else:
            given, why = unknown_tool_legs(repo, tool, spec["unknown_tool_legs"])
            add_legs(legs, given, why)
    return legs


def opencode_secret_gaps(perm: dict, repo: Repo) -> list[str]:
    spec, gaps = repo.map["opencode"], []
    entry = effective_entry(perm, "read", spec)
    exposed = [p for p in repo.map["secret_probe_paths"] if action_for(entry, p) == "allow"]
    if allowed_patterns(entry) and exposed:
        gaps.append(f"read is allowed for {', '.join(exposed[:3])}")
    for pattern in allowed_patterns(effective_entry(perm, "bash", spec)):
        given, _ = bash_legs(repo.map["bash"], pattern)
        if "private" in given:
            gaps.append(f"bash `{pattern}` can print files or env")
    return gaps + external_dir_gaps(allowed_patterns(effective_entry(perm, "external_directory", spec)), repo)


def external_dir_gaps(patterns: list, repo: Repo) -> list[str]:
    probes = repo.map["secret_probe_paths"]
    return [f"external_directory `{p}` reaches secret paths" for p in patterns
            if p in ("*", "**", "/**", "~/**") or any(glob_matches(p, probe) or glob_matches(p, "/" + probe) for probe in probes)]


def opencode_file_agent(repo: Repo, rel: str) -> Agent:
    perm = permission_block(front_matter(read_text(repo.root, rel)))
    return Agent(rel, "opencode", opencode_legs(perm, repo), opencode_secret_gaps(perm, repo))


def opencode_config_agents(repo: Repo, rel: str) -> list[Agent]:
    cfg = read_json(repo.root, rel) or {}
    top = cfg.get("permission") if isinstance(cfg.get("permission"), dict) else {}
    agents = cfg.get("agent") if isinstance(cfg.get("agent"), dict) else {}
    subjects = {f"{rel}#{name}": {**top, **((body.get("permission") or {}) if isinstance(body, dict) else {})}
                for name, body in agents.items()}
    if top and not agents:
        subjects[rel] = dict(top)
    refs = env_ref_gaps(json.dumps(cfg), repo)
    return [Agent(subject, "opencode", opencode_legs(perm, repo), opencode_secret_gaps(perm, repo) + refs)
            for subject, perm in subjects.items()]


def env_ref_gaps(text: str, repo: Repo) -> list[str]:
    words = repo.map["secret_words"]
    names = sorted(set(re.findall(r"\{env:([A-Za-z0-9_]+)\}", text)))
    return [f"config passes secret env {n} with {{env:}}; use {{file:<path>}}" for n in names
            if any(w in n.upper() for w in words)]


# ---------------------------------------------------------------- Claude Code

def claude_rule(entry: str) -> tuple[str, str]:
    """`Bash(git diff:*)` -> (Bash, git diff *). A bare tool name has an empty argument."""
    match = re.match(r"^([^()]+?)(?:\((.*)\))?$", entry.strip())
    if not match:
        return entry, ""
    return match.group(1), (match.group(2) or "").replace(":*", " *")


def claude_entry_legs(tool: str, arg: str, repo: Repo) -> tuple[list, str]:
    spec = repo.map["claude"]
    if tool == "Bash":
        return bash_legs(repo.map["bash"], arg or "*")
    if tool in spec["tool_legs"]:
        return spec["tool_legs"][tool], f"{tool} is allowed"
    return unknown_tool_legs(repo, tool, spec["unknown_tool_legs"])


def claude_legs(allow: list, repo: Repo) -> dict:
    legs = empty_legs()
    for entry in allow:
        given, why = claude_entry_legs(*claude_rule(str(entry)), repo)
        add_legs(legs, given, why)
    return legs


def uncovered_probes(deny: list, repo: Repo) -> list[str]:
    """Probe paths that no `Read(...)` deny rule covers."""
    rules = [claude_rule(str(d)) for d in deny]
    patterns = [arg for tool, arg in rules if tool == "Read"]
    return [p for p in repo.map["secret_probe_paths"] if not any(glob_matches(pat, p) for pat in patterns)]


def secret_env_names(env: dict, repo: Repo) -> list[str]:
    return [name for name in env if any(w in name.upper() for w in repo.map["secret_words"])]


def claude_settings_gaps(cfg: dict, perms: dict, repo: Repo) -> list[str]:
    gaps = []
    uncovered = uncovered_probes(perms.get("deny") or [], repo)
    if uncovered:
        gaps.append(f"permissions.deny has no Read rule for {', '.join(uncovered[:3])}")
    return gaps + [f"env passes {name}" for name in secret_env_names(cfg.get("env") or {}, repo)]


def claude_settings_agent(repo: Repo, rel: str) -> list[Agent]:
    cfg = read_json(repo.root, rel) or {}
    perms = cfg.get("permissions") if isinstance(cfg.get("permissions"), dict) else None
    if perms is None and not cfg.get("env"):
        return []
    perms = perms or {}
    legs = claude_legs(perms.get("allow") or [], repo)
    mode = perms.get("defaultMode")
    if mode in repo.map["claude"]["wide_default_modes"]:
        add_legs(legs, LEGS, f"defaultMode {mode} allows every tool")
    return [Agent(rel, "claude", legs, claude_settings_gaps(cfg, perms, repo))]


def settings_deny(repo: Repo) -> list:
    deny: list = []
    for rel in repo.files:
        if CLAUDE_SETTINGS.search(rel):
            deny += ((read_json(repo.root, rel) or {}).get("permissions") or {}).get("deny") or []
    return deny


def claude_subagent(repo: Repo, rel: str) -> Agent:
    fm = front_matter(read_text(repo.root, rel))
    listed = [t.strip() for t in str(fm.get("tools", "")).split(",") if t.strip()]
    if not listed:
        inherit = ["no `tools:` list, so it inherits every tool"]
        return Agent(rel, "claude", {leg: list(inherit) for leg in LEGS}, [])
    reads = ["Bash"] + repo.map["claude"]["read_tools"]
    gaps = []
    uncovered = uncovered_probes(settings_deny(repo), repo) if any(t.split("(")[0] in reads for t in listed) else []
    if uncovered:
        gaps.append(f"it can read files and the repo's settings deny no Read of {', '.join(uncovered[:3])}")
    return Agent(rel, "claude", claude_legs(listed, repo), gaps)


# ---------------------------------------------------------------- n8n

def n8n_workflow(repo: Repo, rel: str) -> dict | None:
    cfg = read_json(repo.root, rel)
    nodes = cfg.get("nodes") if cfg else None
    if not isinstance(nodes, list) or not isinstance(cfg.get("connections"), dict):
        return None
    return cfg if all(isinstance(n, dict) and "type" in n for n in nodes) else None


def bare_type(node: dict) -> str:
    return str(node.get("type", "")).split(".")[-1]


def is_llm_node(node: dict, spec: dict) -> bool:
    kind, text = str(node.get("type", "")), json.dumps(node.get("parameters", {}))
    if "langchain" in kind:
        return any(w in kind for w in spec["llm_type_words"])
    return bare_type(node) == "httpRequest" and any(w in text for w in spec["llm_url_words"])


def url_is_internal(url: str, spec: dict) -> bool:
    """A literal LAN host, or a URL built from an env var whose name says it is a URL, is a place the deployer chose."""
    text = url.lstrip("=").strip()
    if "$env." in text and any(w in text for w in spec["internal_env_words"]):
        return True
    host = re.sub(r"^\w+://", "", text).split("/")[0].split(":")[0].lower()
    if re.match(r"^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|127\.)", host):
        return True
    return any(w in host for w in spec["internal_host_words"])


def node_legs(node: dict, spec: dict) -> dict:
    legs, bare, name = empty_legs(), bare_type(node), node.get("name")
    for leg, key in (("private", "private_types"), ("untrusted", "untrusted_types"), ("external", "external_types")):
        if bare in spec[key]:
            add_legs(legs, [leg], f"node {name} is {bare}")
    params = node.get("parameters", {})
    if bare == "webhook" and params.get("authentication", "none") == "none":
        add_legs(legs, ["untrusted"], f"webhook {name} has no authentication")
    url = str(params.get("url", ""))
    if bare == "httpRequest" and not url_is_internal(url, spec):
        add_legs(legs, ["external"], f"node {name} calls a host outside the LAN")
    if bare == "httpRequest" and any(w in url for w in spec["untrusted_url_words"]):
        add_legs(legs, ["untrusted"], f"node {name} fetches web content through {url[:60]}")
    return legs


def n8n_secret_gaps(nodes: list, repo: Repo) -> list[str]:
    gaps = []
    for node in nodes:
        params = node.get("parameters", {})
        scoped = " ".join([str(params.get("jsCode", "")), json.dumps(params.get("jsonBody", "")),
                           json.dumps(params.get("bodyParameters", "")), str(params.get("body", ""))])
        names = set(re.findall(r"\$env\.([A-Za-z0-9_]+)", scoped))
        gaps += [f"node {node.get('name')} reads $env.{n} in code or a body; use an n8n credential"
                 for n in sorted(secret_env_names(dict.fromkeys(names), repo))]
    return gaps


def n8n_agent(repo: Repo, rel: str) -> Agent | None:
    cfg = n8n_workflow(repo, rel)
    spec = repo.map["n8n"]
    if cfg is None or not any(is_llm_node(n, spec) for n in cfg["nodes"]):
        return None
    legs = empty_legs()
    for node in cfg["nodes"]:
        for leg, whys in node_legs(node, spec).items():
            for why in whys:
                add_legs(legs, [leg], why)
    return Agent(rel, "n8n", legs, n8n_secret_gaps(cfg["nodes"], repo))


# ---------------------------------------------------------------- discovery and the two agent rules

def one(agent: Agent | None) -> list[Agent]:
    return [agent] if agent else []


DISCOVERERS = (
    (OPENCODE_AGENT, lambda repo, rel: [opencode_file_agent(repo, rel)]),
    (OPENCODE_CONFIG, opencode_config_agents),
    (CLAUDE_AGENT, lambda repo, rel: [claude_subagent(repo, rel)]),
    (CLAUDE_SETTINGS, claude_settings_agent),
    (re.compile(r"\.json$"), lambda repo, rel: one(n8n_agent(repo, rel))),
)


def discover(repo: Repo) -> list[Agent]:
    """Each tracked file goes to the first reader whose pattern matches it."""
    agents: list[Agent] = []
    for rel in repo.files:
        reader = next((read for pattern, read in DISCOVERERS if pattern.search(rel)), None)
        agents += reader(repo, rel) if reader else []
    return agents


def trifecta_findings(agents: list[Agent]) -> list[Finding]:
    found = []
    for agent in agents:
        if not all(agent.legs[leg] for leg in LEGS):
            continue
        parts = "; ".join(f"{LEG_TITLES[leg]} ({agent.legs[leg][0]})" for leg in LEGS)
        found.append(Finding("as-trifecta", agent.subject, f"{agent.kind} agent holds all three legs: {parts}",
                             "remove one leg, or split the agent in two, or waive it with a control in .agent-safety-allow"))
    return found


def secret_findings(agents: list[Agent]) -> list[Finding]:
    return [Finding("as-secrets-denied", a.subject, f"{a.kind} agent can reach secrets: {gap}",
                    "deny reads of .env, *.key, *.pem, .ssh, credentials and the vault token; pass no secret env var")
            for a in agents for gap in a.secret_gaps]


# ---------------------------------------------------------------- as-sandbox

def code_lines(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def bwrap_findings(repo: Repo, rel: str, text: str) -> list[Finding]:
    code = code_lines(text)
    if not re.search(r"[\"'\s]bwrap[\"'\s]", code) or not re.search(r"--(unshare|ro-bind|bind)", code):
        return []
    spec = repo.map["sandbox"]
    needed = spec["bwrap_required_flags"] + ([spec["bwrap_env_flag"]] if re.search(spec["bwrap_env_use"], code) else [])
    missing = [f for f in needed if f not in code]
    if not missing:
        return []
    return [Finding("as-sandbox", rel, f"bwrap command lacks {', '.join(missing)}",
                    "add the flags: gates run with the network off, a private pid space and an empty env")]


def runs_agent(text: str, repo: Repo) -> bool:
    return any(re.search(word, text) for word in repo.map["sandbox"]["agent_words"])


def unit_runs_agent(text: str, repo: Repo) -> bool:
    """The unit's own command is an agent CLI, or it sets OPENCODE_BIN. A path, a comment or a user name does not count."""
    spec = repo.map["sandbox"]
    for line in text.splitlines():
        if line.startswith("Environment=") and any(line[12:].lstrip('"').startswith(name + "=") for name in spec["unit_agent_env"]):
            return True
        words = line[len("ExecStart="):].lstrip("-@+!").split() if line.startswith("ExecStart=") else []
        if any(w.split("/")[-1] in spec["unit_agent_commands"] for w in words[:1]):
            return True
    return False


def unit_findings(repo: Repo, rel: str, text: str) -> list[Finding]:
    spec = repo.map["sandbox"]
    if "ExecStart=" not in text or not unit_runs_agent(text, repo):
        return []
    lines = {line.strip() for line in text.splitlines()}
    missing = [d for d in spec["unit_required"] if d not in lines]
    if not any(line.startswith(tuple(spec["unit_egress_any"])) for line in lines):
        missing.append("IPAddressDeny= or PrivateNetwork=true")
    if not missing:
        return []
    return [Finding("as-sandbox", rel, f"systemd unit runs an agent without {', '.join(missing)}",
                    "add the directives to the [Service] section; allow only the addresses the agent needs")]


def compose_services(text: str) -> list[tuple[str, str]]:
    """(name, body) for each service under a top-level `services:` key, by indentation."""
    parts = re.split(r"^services:\s*$", text, maxsplit=1, flags=re.M)
    if len(parts) < 2:
        return []
    chunks = re.split(r"^  (?=[\w.-]+:\s*$)", parts[1], flags=re.M)
    return [(c.split(":", 1)[0], c) for c in chunks[1:]]


def compose_findings(repo: Repo, rel: str, text: str) -> list[Finding]:
    spec, found = repo.map["sandbox"], []
    for name, body in compose_services(text):
        if not runs_agent(name + "\n" + body, repo):
            continue
        bad = [w for w in spec["compose_forbidden"] if w in body]
        bad += [f"no {w}" for w in spec["compose_required"] if w not in body]
        if bad:
            found.append(Finding("as-sandbox", f"{rel}#{name}", f"agent service: {', '.join(bad)}",
                                 "add `security_opt: [no-new-privileges:true]`; drop privileged, host network and docker.sock"))
    return found


def env_pass_findings(repo: Repo, rel: str, text: str) -> list[Finding]:
    names = "|".join(repo.map["sandbox"]["env_pass_names"])
    pattern = re.compile(r"^\s*(\w*(?:%s)\w*)\s*=\s*([(\[][^)\]]*[)\]])" % names, re.M)
    found = []
    for match in pattern.finditer(code_lines(text)):
        listed = re.findall(r"[\"']([A-Za-z0-9_]+)[\"']", match.group(2))
        bad = secret_env_names(dict.fromkeys(listed), repo)
        if bad:
            found.append(Finding("as-sandbox", rel, f"{match.group(1)} passes secret env {', '.join(bad)} to child processes",
                                 "pass only the names a child needs; give secrets as files"))
    return found


def file_sandbox_findings(repo: Repo, rel: str, text: str) -> list[Finding]:
    if rel.endswith((".py", ".sh", ".bash")):
        return bwrap_findings(repo, rel, text) + env_pass_findings(repo, rel, text)
    if rel.endswith(".service"):
        return unit_findings(repo, rel, text)
    if COMPOSE_FILE.search(rel):
        return compose_findings(repo, rel, text)
    return []


def sandbox_findings(repo: Repo) -> list[Finding]:
    found: list[Finding] = []
    for rel in repo.files:
        if rel.endswith(SCANNED_SUFFIXES):
            found += file_sandbox_findings(repo, rel, read_text(repo.root, rel))
    return found


# ---------------------------------------------------------------- waivers and the repo map

def waiver_problem(match, line_number: int) -> Finding | None:
    reason = (match.group(3) or "").strip() if match else ""
    needs_control = bool(match) and match.group(1) == "as-trifecta"
    if match and len(reason.split()) >= 3 and (not needs_control or "control:" in reason):
        return None
    return Finding("as-waivers-need-reason", f"{ALLOW_FILE}:{line_number}", "waiver has no usable reason",
                   "write `<rule> <glob> # <reason>`; a trifecta waiver adds `; control: <what limits the damage>`")


def parse_allow(root: Path) -> tuple[list[tuple[str, str]], list[Finding]]:
    waivers, bad = [], []
    for number, raw in enumerate(read_text(root, ALLOW_FILE).splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = ALLOW_LINE.match(line)
        problem = waiver_problem(match, number)
        if problem:
            bad.append(problem)
        else:
            waivers.append((match.group(1), match.group(2)))
    return waivers, bad


def tool_entry_legs(body) -> list | None:
    legs = body.get("legs") if isinstance(body, dict) else None
    if not isinstance(legs, list) or not all(leg in LEGS for leg in legs) or len(str(body.get("why", "")).split()) < 3:
        return None
    return legs


def load_repo_map(root: Path) -> tuple[dict, list[Finding]]:
    cfg = read_json(root, REPO_MAP_FILE) or {}
    tools, bad = {}, []
    for key, body in (cfg.get("tools") or {}).items():
        legs = tool_entry_legs(body)
        if legs is None:
            bad.append(Finding("as-waivers-need-reason", f"{REPO_MAP_FILE}:{key}", "tool entry needs legs and a `why`",
                               'write {"tools": {"<tool>": {"legs": ["external"], "why": "<reason>"}}}'))
        else:
            tools[key] = legs
    return tools, bad


def waived(finding: Finding, waivers: list[tuple[str, str]]) -> bool:
    return any(rule == finding.rule and fnmatch.fnmatchcase(finding.subject, glob) for rule, glob in waivers)


# ---------------------------------------------------------------- main

def load_map() -> dict | None:
    try:
        return json.loads(MAP_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def run(root: Path, files: list[str], shared_map: dict) -> list[Finding]:
    extra, map_problems = load_repo_map(root)
    waivers, allow_problems = parse_allow(root)
    repo = Repo(root, files, shared_map, extra)
    agents = discover(repo)
    found = trifecta_findings(agents) + secret_findings(agents) + sandbox_findings(repo)
    return [f for f in found if not waived(f, waivers)] + map_problems + allow_problems


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else ".")
    files, shared_map = tracked_files(root), load_map()
    if files is None or shared_map is None:
        print("agent-safety-check: not a git repo, or agent-safety-map.json is missing", file=sys.stderr)
        return 2
    found = run(root, files, shared_map)
    for item in found:
        print(item.line())
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
