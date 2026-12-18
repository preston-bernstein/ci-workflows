#!/usr/bin/env python3
"""Which locked packages are dev-only. Pack: supply-chain, rule sc-licenses. Read by supply-chain-check.py and
supply-chain-licenses.py; it is not run on its own. Standard library only, no network.

    dev_only(LOCKFILE)  ->  set of `name@version` keys (the keys supply-chain-check.py's lock readers use)

A package is dev-only when nothing the project ships reaches it. The answer comes from the lockfile alone, except for
yarn, whose lockfile does not say: there the project's package.json files (and the workspaces they list) name the roots.

  * uv.lock: not reachable from the `dependencies` or `optional-dependencies` of the project's own packages (the
    `source = { editable | virtual }` ones). A package only in `[package.dev-dependencies]` groups is dev-only.
  * pnpm-lock.yaml: `dev: true` on the package entry (lockfile v6 to v8), else (v9) not reachable from the importers'
    `dependencies` or `optionalDependencies` through the `snapshots`.
  * yarn.lock: not reachable from `dependencies` or `optionalDependencies` of the root package.json files.
  * Any other lockfile (go.sum, Cargo.lock): empty, so every package counts as runtime.

When the lockfile cannot be read, or has no project root to start from, the answer is the empty set: a package is never
called dev-only on a guess.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

try:
    import tomllib
except ImportError:         # Python before 3.11: no TOML reader, so uv.lock reports nothing dev-only
    tomllib = None

LOCAL_SOURCE = re.compile(r"@(?:workspace|link|portal):")      # the project's own packages: not locked third-party code
PEERS = re.compile(r"\(.*$")
YAML_KEY = re.compile(r"""^\s*(?:'([^']+)'|"([^"]+)"|([^\s'"#\-][^:]*?)):(?:\s+(.*?))?\s*$""")


def reachable(roots: set[str], edges: dict[str, set[str]]) -> set[str]:
    """Every key reachable from the roots (roots included) along the edges."""
    seen: set[str] = set()
    todo = list(roots)
    while todo:
        key = todo.pop()
        if key not in seen:
            seen.add(key)
            todo.extend(edges.get(key, ()))
    return seen


def only_from(dev_roots: set[str], runtime_roots: set[str], edges: dict[str, set[str]]) -> set[str]:
    """Keys that dev roots reach and runtime roots do not. A package nothing reaches is not dev-only: it is not known."""
    return reachable(dev_roots, edges) - reachable(runtime_roots, edges)


# ---- uv.lock

def py_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def uv_keys(package: dict) -> str:
    return f"{py_name(package.get('name', ''))}@{package.get('version', '')}"


def uv_is_root(package: dict) -> bool:
    source = package.get("source")
    return isinstance(source, dict) and ("editable" in source or "virtual" in source)


def uv_dependency_keys(entries: list, by_name: dict[str, list[str]]) -> set[str]:
    """The keys a `dependencies = [{ name, version? }]` list points at; with no version, every locked version of the name."""
    found: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        candidates = by_name.get(py_name(str(entry.get("name", ""))), [])
        pinned = f"{py_name(str(entry.get('name', '')))}@{entry.get('version')}"
        found.update([pinned] if pinned in candidates else candidates)
    return found


def uv_runtime_entries(package: dict) -> list:
    extras = package.get("optional-dependencies")
    optional = [dep for group in (extras.values() if isinstance(extras, dict) else []) for dep in group]
    return list(package.get("dependencies") or []) + optional


def uv_dev_groups(package: dict) -> list[list]:
    groups = package.get("dev-dependencies")
    return [g for g in (groups.values() if isinstance(groups, dict) else []) if isinstance(g, list)]


def uv_packages(text: str) -> list[dict]:
    """The `[[package]]` tables of a uv.lock, or [] when there is no TOML reader or the text is not TOML."""
    if tomllib is None:
        return []
    try:
        return tomllib.loads(text).get("package") or []
    except tomllib.TOMLDecodeError:
        return []


def uv_dev_only(text: str) -> set[str]:
    packages = uv_packages(text)
    roots = [p for p in packages if uv_is_root(p)]
    by_name: dict[str, list[str]] = {}
    for package in packages:
        by_name.setdefault(py_name(package.get("name", "")), []).append(uv_keys(package))
    edges = {uv_keys(p): uv_dependency_keys(uv_runtime_entries(p), by_name) for p in packages}
    runtime = set().union(*(edges[uv_keys(p)] for p in roots))
    dev = set().union(*(uv_dependency_keys(group, by_name) for p in roots for group in uv_dev_groups(p)))
    return only_from(dev, runtime, edges) - {uv_keys(p) for p in roots}


# ---- pnpm-lock.yaml: a small reader for the part of YAML that lockfile uses (nested maps)

def yaml_tree(text: str) -> dict:
    """Nested `key: value` lines as dicts (a key with no value holds a dict). Lists and flow maps stay as plain strings."""
    root: dict = {}
    stack: list[tuple[int, dict]] = [(-1, root)]
    for line in text.splitlines():
        found = YAML_KEY.match(line)
        if not found or line.lstrip().startswith(("#", "- ")):
            continue
        indent = len(line) - len(line.lstrip())
        while stack[-1][0] >= indent:
            stack.pop()
        key = next(part for part in found.groups()[:3] if part is not None)
        value = found.group(4)
        child: dict | str = {} if value in (None, "") else value.strip("'\"")
        stack[-1][1][key] = child
        if isinstance(child, dict):
            stack.append((indent, child))
    return root


def pnpm_key(spec: str) -> str:
    """`name@version` from `/name@1.0.0(peer@2.0.0)`, `name@1.0.0` or a `name` plus version pair already joined."""
    return PEERS.sub("", spec.strip().lstrip("/"))


def pnpm_dependency_keys(deps: object) -> set[str]:
    """Keys for a `name: version` map; a `link:` or `file:` version is a workspace package, not a locked one."""
    found: set[str] = set()
    for name, value in (deps.items() if isinstance(deps, dict) else []):
        version = value.get("version") if isinstance(value, dict) else value
        if not isinstance(version, str) or version.startswith(("link:", "file:", "workspace:")):
            continue
        found.add(pnpm_key(version) if re.match(r"^[^:()]+@", version) else f"{name}@{pnpm_key(version)}")
    return found


def pnpm_snapshot_edges(body: object) -> set[str]:
    deps = body if isinstance(body, dict) else {}
    return pnpm_dependency_keys(deps.get("dependencies")) | pnpm_dependency_keys(deps.get("optionalDependencies"))


def pnpm_flags(text: str) -> dict[str, bool]:
    """key -> True when every entry of the package under `packages:` says `dev: true` (lockfile v6 to v8)."""
    flags: dict[str, bool] = {}
    section = re.search(r"^packages:\s*$(.*?)(?=^\S|\Z)", text, re.M | re.S)
    key = ""
    for line in (section.group(1) if section else "").splitlines():
        entry = re.match(r"^  ['\"]?/?([^'\"\s]+?)['\"]?:\s*(?:\{.*)?$", line)
        if entry and "@" in entry.group(1)[1:]:
            key = pnpm_key(entry.group(1))
        elif entry:
            key = ""
        flag = re.match(r"^    dev:\s*(true|false)\s*$", line)
        if flag and key:
            flags[key] = flags.get(key, True) and flag.group(1) == "true"
    return flags


def pnpm_importers(tree: dict) -> list[dict]:
    importers = tree.get("importers")
    return [v for v in importers.values() if isinstance(v, dict)] if isinstance(importers, dict) else [tree]


def pnpm_dev_only(text: str) -> set[str]:
    flags = pnpm_flags(text)
    if flags:
        return {key for key, dev in flags.items() if dev}
    tree = yaml_tree(text)
    snapshots = tree.get("snapshots")
    if not isinstance(snapshots, dict):
        return set()
    edges = {pnpm_key(name): pnpm_snapshot_edges(body) for name, body in snapshots.items()}      # a leaf is `name: {}`, a string here
    importers = pnpm_importers(tree)
    runtime = set().union(*(pnpm_snapshot_edges(importer) for importer in importers))
    dev = set().union(*(pnpm_dependency_keys(importer.get("devDependencies")) for importer in importers))
    return only_from(dev, runtime, edges) & set(edges)


# ---- yarn.lock (classic and berry), with the package.json files that name the roots

def yarn_descriptor(raw: str) -> tuple[str, str]:
    """`name@range` as a (name, range) pair; the range starts after the first `@` that is not a scope's."""
    spec = raw.strip().strip('"')
    cut = spec.index("@", 1) if "@" in spec[1:] else len(spec)
    return spec[:cut], spec[cut + 1:]


def yarn_entries(text: str) -> list[tuple[str, list[tuple[str, str]], list[tuple[str, str]]]]:
    """(key, descriptors, dependencies) per entry; dependencies hold `dependencies` and `optionalDependencies` as (name, range)."""
    entries = []
    for block in re.split(r"\n(?=\S)", text):
        header = block.split("\n", 1)[0]
        version = re.search(r'^\s+version:?\s+"?([^"\s]+)"?\s*$', block, re.M)
        if not header.endswith(":") or header.startswith(("#", "__metadata")) or not version or LOCAL_SOURCE.search(block):
            continue
        descriptors = [yarn_descriptor(part) for part in header.rstrip(":").split(",")]
        entries.append((f"{descriptors[0][0]}@{version.group(1)}", descriptors, yarn_block_dependencies(block)))
    return entries


def yarn_block_dependencies(block: str) -> list[tuple[str, str]]:
    deps = []
    for part in re.finditer(r"^ {2,4}(?:dependencies|optionalDependencies):?\s*\n((?: {4,6}\S.*\n?)+)", block, re.M):
        deps += [yarn_descriptor_pair(line) for line in part.group(1).splitlines()]
    return [d for d in deps if d]


def yarn_descriptor_pair(line: str) -> tuple[str, str] | None:
    """`name "range"` (classic) or `name: range` (berry) as (name, range)."""
    found = re.match(r'^\s+"?([^"\s:]+)"?:?\s+"?([^"]*?)"?\s*$', line)
    return (found.group(1), found.group(2)) if found else None


def yarn_workspace_files(root: Path, data: dict) -> list[Path]:
    workspaces = data.get("workspaces")
    patterns = workspaces.get("packages", []) if isinstance(workspaces, dict) else workspaces
    return [root / "package.json"] + [p for pattern in (patterns if isinstance(patterns, list) else [])
                                      if isinstance(pattern, str) for p in sorted(root.glob(f"{pattern}/package.json"))]


def yarn_root_dependencies(root: Path) -> tuple[list[tuple[str, str]], list[tuple[str, str]]] | None:
    """(runtime, dev) (name, range) pairs of the root package.json and its workspaces, or None with no readable root."""
    try:
        files = yarn_workspace_files(root, json.loads((root / "package.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None
    runtime: list[tuple[str, str]] = []
    dev: list[tuple[str, str]] = []
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for fields, pairs in ((("dependencies", "optionalDependencies"), runtime), (("devDependencies",), dev)):
            for field in fields:
                deps = data.get(field)
                pairs += [(name, str(rng)) for name, rng in (deps.items() if isinstance(deps, dict) else [])]
    return runtime, dev


def yarn_dev_only(text: str, root: Path) -> set[str]:
    roots = yarn_root_dependencies(root)
    if roots is None:
        return set()
    entries = yarn_entries(text)
    by_descriptor = {(name, rng): key for key, descriptors, _ in entries for name, rng in descriptors}

    def resolve(pair: tuple[str, str]) -> str:
        name, rng = pair
        return by_descriptor.get(pair) or by_descriptor.get((name, f"npm:{rng}")) or ""

    edges = {key: {resolve(d) for d in deps} - {""} for key, _, deps in entries}
    runtime, dev = ({resolve(pair) for pair in pairs} - {""} for pairs in roots)
    return only_from(dev, runtime, edges) & set(edges)


# ---- the entry point

def dev_only(lock: Path) -> set[str]:
    """The dev-only `name@version` keys of a lockfile (see the module doc). An unreadable lockfile has none."""
    try:
        text = lock.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    if lock.name == "uv.lock":
        return uv_dev_only(text)
    if lock.name == "pnpm-lock.yaml":
        return pnpm_dev_only(text)
    if lock.name == "yarn.lock":
        return yarn_dev_only(text, lock.parent)
    return set()
