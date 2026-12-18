#!/usr/bin/env python3
"""List, and with --delete remove, the copied gate files a repo no longer needs once it fetches the bundle.

    gates.sh adopt [--delete]        (runs this with the repo root)

A file counts when it is tracked by git and either (a) its name is a bundle script and its bytes match the bundle, or
(b) its name is a bundle script but the bytes differ (an older or edited copy: the gate runs from the bundle instead), or
(c) it sits in a vendored styles folder, a gate-tools or core-tools folder, or is a .vale.ini that only differs from the
central one by its StylesPath. Per-repo config (.core-config, .writing-allow, .golangci.yml and so on) is never listed.
Run the gates afterwards: a repo that had edited its copy sees the bundle's rules.
"""
from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

BUNDLE = Path(__file__).resolve().parent.parent
TOOL_DIRS = ("gate-tools", "core-tools")
STYLE_MARKERS = ("styles/House/", "styles/HouseDocs/")
# Bundle files that are also per-repo config: .kube-linter.yaml is read from the repo root and a repo edits its own;
# commitlint.config.json at the root may serve a commit-msg hook. Only a copy in scripts/ (beside a copied gate) is a gate copy.
NEVER_LISTED = {".kube-linter.yaml"}
SCRIPTS_ONLY = {"commitlint.config.json"}


def tracked(root: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(root), "ls-files"], capture_output=True, text=True, check=True)
    return out.stdout.splitlines()


def bundle_scripts() -> dict[str, str]:
    """name -> sha256 for every bundle file a repo might have copied: the files at the top and in each pack folder (not tools/)."""
    skip = {"SHA256SUMS", "MANIFEST.json", "README.md", "gates.sh", "tiers.tsv", *NEVER_LISTED}
    found = [p for p in BUNDLE.glob("*") if p.is_file()] + [p for p in BUNDLE.glob("*/*") if p.is_file() and p.parent.name != "tools"]
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in found if p.name not in skip}


def is_style_file(rel: str) -> bool:
    return any(marker in rel for marker in STYLE_MARKERS) or rel.endswith(("styles/NOTICE.md", "styles/house-manifest.json")) \
        or any(part in rel for part in ("styles/Google/", "styles/write-good/", "styles/HouseNotes/"))


def is_tool_file(rel: str) -> bool:
    parts = rel.split("/")
    return any(d in parts[:-1] for d in TOOL_DIRS)


def meaningful(text: str) -> list[str]:
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#") and not ln.startswith("StylesPath")]


def is_central_vale_ini(root: Path, rel: str) -> bool:
    if Path(rel).name not in (".vale.ini", "_vale.ini"):
        return False
    return meaningful((root / rel).read_text()) == meaningful((next(BUNDLE.glob("*/vale-central.ini"))).read_text())


def classify(root: Path, rel: str, scripts: dict[str, str]) -> str | None:
    name = Path(rel).name
    if name in SCRIPTS_ONLY and Path(rel).parent.name != "scripts":
        return None
    if name in scripts and not rel.startswith("gates/"):
        same = hashlib.sha256((root / rel).read_bytes()).hexdigest() == scripts[name]
        return "same as the bundle" if same else "older or edited copy"
    if is_style_file(rel) or is_tool_file(rel):
        return "vendored styles or tool installer"
    if is_central_vale_ini(root, rel):
        return ".vale.ini identical to the central one"
    return None


def report(found: dict[str, str]) -> None:
    summary: dict[str, int] = {}
    for rel, why in sorted(found.items()):
        summary[why] = summary.get(why, 0) + 1
        if not why.startswith("vendored"):
            print(f"{why}: {rel}")  # log-allow: print the adopt report is this CLI's output
    for why, count in sorted(summary.items()):
        print(f"{count} files: {why}")  # log-allow: print the adopt report is this CLI's output


def main(argv: list[str]) -> int:
    paths = [a for a in argv if not a.startswith("--")]
    root = Path(paths[0] if paths else ".").resolve()
    scripts = bundle_scripts()
    found = {rel: why for rel in tracked(root) if (why := classify(root, rel, scripts))}
    report(found)
    if "--delete" in argv and found:
        subprocess.run(["git", "-C", str(root), "rm", "-q", "--", *found], check=True)
        print(f"removed {len(found)} files; now run: bash scripts/gates.sh run <gates>")  # log-allow: print the adopt report is this CLI's output
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
