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

SCAN_SKIP_DIRS = {"node_modules", "vendor", "__pycache__", "dist", "build", "coverage", "venv", "third_party", "generated", "site-packages"}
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


# A repo "has code" when it holds a source file of a language a pack covers. Generated files do not count; dot-dirs and
# vendored dirs are never scanned (SCAN_SKIP_DIRS). Must equal CODE_PATTERNS and NOT_CODE_PATTERNS in scripts/repo_scan.py.
CODE_PATTERNS = ["*.py", "*.js", "*.jsx", "*.mjs", "*.cjs", "*.ts", "*.tsx", "*.mts", "*.cts", "*.go", "*.java", "*.sh",
                 "*.bash", "Dockerfile", "Dockerfile.*", "*.Dockerfile", "*.dockerfile"]
NOT_CODE_PATHS = ["scripts/gates.sh"]      # the bundle runner every adopting repo copies
NOT_CODE_PATTERNS = ["*.d.ts", "*.d.mts", "*.d.cts", "*_pb2.py", "*_pb2_grpc.py", "*.pb.go", "*.min.js"]


def has_code(root: Path) -> bool:
    for seen, rel in enumerate(scan_paths(root, set()), start=1):
        if seen > SCAN_MAX_ENTRIES:
            return False
        name = os.path.basename(rel)
        if matches_any(name, CODE_PATTERNS) and not matches_any(name, NOT_CODE_PATTERNS) and rel not in NOT_CODE_PATHS:
            return True
    return False


def package_deps(package_json: Path) -> set[str]:
    try:
        manifest = json.loads(package_json.read_text())
    except (OSError, json.JSONDecodeError):
        return set()
    if not isinstance(manifest, dict):
        return set()
    return {name for key in ("dependencies", "devDependencies") if isinstance(manifest.get(key), dict) for name in manifest[key]}


def manifest_deps(root: Path) -> list[set[str]]:
    """One dependency set per package.json in the repo, root and nested."""
    found = [package_deps(root / rel) for rel in scan_paths(root, set()) if os.path.basename(rel) == "package.json"]
    return found or [set()]


def deps_ok(detect: dict, manifests: list[set[str]]) -> bool:
    """One package.json must hold every `requires` entry and no `excludes` entry."""
    requires = set(detect.get("requires") or [])
    excludes = set(detect.get("excludes") or [])
    return any(requires <= deps and not excludes & deps for deps in manifests)


def files_ok(files_any: list[str], greenfield: bool, root: Path) -> bool:
    if files_any and not files_match(root, files_any) and not (greenfield and is_greenfield(root)):
        return False
    return not (greenfield and not files_any and not is_greenfield(root))


def own_rules(detect: dict) -> bool:
    return bool(detect.get("requires") or detect.get("files_any") or detect.get("greenfield") is True)


def detect_matches(detect: dict, manifests: list[set[str]], root: Path) -> bool:
    files_any = detect.get("files_any") or []
    greenfield = detect.get("greenfield") is True
    if not own_rules(detect):
        return False
    return deps_ok(detect, manifests) and files_ok(files_any, greenfield, root)


def is_always(detect: dict) -> bool:
    """always: true, or code: true alone (no file or package rule of its own)."""
    return detect.get("always") is True or (detect.get("code") is True and not own_rules(detect))


def pack_matches(detect: dict, manifests: list[set[str]], root: Path, code: bool) -> bool:
    if detect.get("code") is True and not code:
        return False
    if is_always(detect):
        return True
    return detect_matches(detect, manifests, root)


def matching_packs(packs: list[dict], root: Path) -> list[dict]:
    manifests = manifest_deps(root)
    code = has_code(root)
    hits = [p for p in packs if pack_matches(p.get("detect") or {}, manifests, root, code)]
    always = [p for p in hits if is_always(p.get("detect") or {})]
    found = [p for p in hits if p not in always]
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
