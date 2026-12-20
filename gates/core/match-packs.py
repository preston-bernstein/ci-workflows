#!/usr/bin/env python3
"""List the stack packs that match a repo, with the gate that enforces each. Pack: core, rule core-gates-matching.

    match-packs.py PACKS_JSON [REPO_ROOT]

PACKS_JSON is the bundle's packs.json, generated from every pack.yaml `detect` block by publish_gates.py (never written
by hand). Prints one `<pack id><TAB><gate>` line per matching pack, `-` as the gate when the bundle has no gate for the
pack; core and the other `detect.always` packs come first. The detect rules mean what scripts/preflight.py means by
them (the agent-config test suite runs both on the same repos), but this file needs only the standard library.
Exit 0 on success, 2 when PACKS_JSON is unreadable.
"""
from __future__ import annotations

import fnmatch
import json
import os
import sys
from pathlib import Path

SCAN_SKIP_DIRS = {"node_modules", "vendor", "__pycache__", "dist", "build", "coverage", "venv"}
# Folders the scan enters although their names start with a dot: workflows and agent definitions live there.
SCAN_DOT_ALLOW = {".github", ".claude", ".opencode"}
GREENFIELD_DOT_ALLOW = {".github"}
SCAN_MAX_ENTRIES = 50_000
SCAN_MAX_DEPTH = 10
NO_GATE = "-"


def matches_any(rel: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(rel, p) or (p.startswith("**/") and fnmatch.fnmatchcase(rel, p[3:])) for p in patterns)


def kept_dirs(dirnames: list[str], depth: int, dot_allow: set[str]) -> list[str]:
    if depth >= SCAN_MAX_DEPTH:
        return []
    return [d for d in dirnames if (not d.startswith(".") or d in dot_allow) and d not in SCAN_SKIP_DIRS]


def scan_paths(root: Path, dot_allow: set[str]):
    """Each file path under root, relative to it; dot-dirs (except dot_allow), vendored dirs and deep folders are pruned."""
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root)
        depth = 0 if rel_dir == "." else rel_dir.count(os.sep) + 1
        dirnames[:] = kept_dirs(dirnames, depth, dot_allow)
        if rel_dir == ".claude" and "worktrees" in dirnames:
            dirnames.remove("worktrees")
        for name in filenames:
            yield name if rel_dir == "." else os.path.join(rel_dir, name)


def files_match(root: Path, patterns: list[str], dot_allow: set[str] = SCAN_DOT_ALLOW) -> bool:
    for seen, rel in enumerate(scan_paths(root, dot_allow), start=1):
        if seen > SCAN_MAX_ENTRIES:
            return False
        if matches_any(rel, patterns):
            return True
    return False


def is_greenfield(root: Path) -> bool:
    return not files_match(root, ["*", "**/*"], GREENFIELD_DOT_ALLOW)


def manifest_deps(root: Path) -> set[str]:
    try:
        manifest = json.loads((root / "package.json").read_text())
    except (OSError, json.JSONDecodeError):
        return set()
    if not isinstance(manifest, dict):
        return set()
    return {name for key in ("dependencies", "devDependencies") if isinstance(manifest.get(key), dict) for name in manifest[key]}


def deps_ok(detect: dict, deps: set[str]) -> bool:
    requires = detect.get("requires") or []
    excludes = detect.get("excludes") or []
    if requires and not all(r in deps for r in requires):
        return False
    return not any(e in deps for e in excludes)


def files_ok(files_any: list[str], greenfield: bool, root: Path) -> bool:
    if files_any and not files_match(root, files_any) and not (greenfield and is_greenfield(root)):
        return False
    return not (greenfield and not files_any and not is_greenfield(root))


def detect_matches(detect: dict, deps: set[str], root: Path) -> bool:
    files_any = detect.get("files_any") or []
    greenfield = detect.get("greenfield") is True
    if not (detect.get("requires") or files_any or greenfield):
        return False
    return deps_ok(detect, deps) and files_ok(files_any, greenfield, root)


def matching_packs(packs: list[dict], root: Path) -> list[dict]:
    deps = manifest_deps(root)
    always = [p for p in packs if (p.get("detect") or {}).get("always") is True]
    found = [p for p in packs if p not in always and detect_matches(p.get("detect") or {}, deps, root)]
    always.sort(key=lambda p: (p["id"] != "core", p["id"]))
    return always + sorted(found, key=lambda p: p["id"])


def load_packs(path: Path) -> list[dict]:
    try:
        return json.loads(path.read_text())["packs"]
    except (OSError, ValueError, KeyError) as err:
        print(f"match-packs: cannot read {path}: {err}", file=sys.stderr)
        raise SystemExit(2) from err


def main(argv: list[str]) -> int:
    if not 1 <= len(argv) <= 2:
        print("usage: match-packs.py PACKS_JSON [REPO_ROOT]", file=sys.stderr)
        return 2
    root = Path(argv[1]) if len(argv) == 2 else Path(".")
    for pack in matching_packs(load_packs(Path(argv[0])), root):
        print(f"{pack['id']}\t{pack.get('gate') or NO_GATE}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
