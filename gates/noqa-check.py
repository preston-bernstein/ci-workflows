#!/usr/bin/env python3
"""Stop new lint suppressions. Pack: python-uv, rule py-no-noqa.

    python3 -I noqa-check.py [ROOT]

Compares the tracked Python files with the merge base of NOQA_BASE (default origin/main). A `# noqa` or `# type: ignore`
that the base does not have is a finding, unless its reason starts with `no other option:` and says why. One that only
moved to another line or file is not new. A file-wide `# ruff: noqa` or `# flake8: noqa` is always a finding.

Old suppressions are not findings, so a repo can adopt this at once and only shrink them.
Exit codes: 0 clean, 1 findings, 2 not a git repo or no base to compare with.
"""
from __future__ import annotations

import io
import os
import re
import subprocess
import sys
import tokenize
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

SUPPRESS = re.compile(r"#\s*(noqa\b|type:\s*ignore\b)", re.IGNORECASE)
FILE_WIDE = re.compile(r"#\s*(ruff|flake8)\s*:\s*noqa\b", re.IGNORECASE)
ALLOWED = re.compile(r"no other option:\s*\S+(\s+\S+){2,}")      # at least three words that say why
HINT = "fix or rename the code; only if nothing else works, end the line with `-- no other option: <why>`"


class Mark(NamedTuple):
    """One suppression comment: where it is, the code it sits on, and its text."""

    path: str
    line: int
    code: str
    comment: str


class GitError(RuntimeError):
    """Git could not answer, so nothing can be compared."""


def git(root: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)
    if out.returncode:
        raise GitError(out.stderr.strip() or f"git {args[0]} failed")
    return out.stdout


def comments(text: str) -> Iterator[tuple[int, str, str]]:
    """(line number, code before the comment, comment). A file that does not parse ends early; ruff reports it."""
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type == tokenize.COMMENT:
                yield token.start[0], "".join(token.line[: token.start[1]].split()), token.string
    except (tokenize.TokenError, SyntaxError):
        return


def marks(path: str, text: str) -> list[Mark]:
    return [Mark(path, line, code, note) for line, code, note in comments(text) if SUPPRESS.search(note) or FILE_WIDE.search(note)]


def merge_base(root: Path) -> str:
    ref = os.environ.get("NOQA_BASE", "origin/main")
    return git(root, "merge-base", "HEAD", ref).strip()


def changed_files(root: Path, base: str) -> list[str]:
    return [p for p in git(root, "diff", "--name-only", "--no-renames", "-z", base, "--", "*.py").split("\0") if p]


def base_marks(root: Path, base: str, paths: list[str]) -> Counter[str]:
    tracked = set(git(root, "ls-tree", "-r", "--name-only", "-z", base).split("\0"))
    return Counter(m.code for p in paths if p in tracked for m in marks(p, git(root, "show", f"{base}:{p}")))


def head_marks(root: Path, paths: list[str]) -> list[Mark]:
    return [m for p in paths if (root / p).is_file() for m in marks(p, (root / p).read_text(encoding="utf-8"))]


def new_marks(found: list[Mark], old: Counter[str]) -> list[Mark]:
    """What the base lacks. Each old one covers one on the same code, so a moved line is not new."""
    left = Counter(old)
    fresh = []
    for mark in found:
        if left[mark.code] > 0:
            left[mark.code] -= 1
        else:
            fresh.append(mark)
    return fresh


def findings(root: Path) -> list[str]:
    base = merge_base(root)
    paths = changed_files(root, base)
    fresh = new_marks(head_marks(root, paths), base_marks(root, base, paths))
    lines = []
    for mark in fresh:
        if FILE_WIDE.search(mark.comment):
            lines.append(f"py-no-noqa {mark.path}:{mark.line} a file-wide suppression; fix: remove it and fix the code")
        elif not ALLOWED.search(mark.comment):
            lines.append(f"py-no-noqa {mark.path}:{mark.line} a new suppression; fix: {HINT}")
    return lines


def main(argv: list[str]) -> int:
    try:
        lines = findings(Path(argv[1] if len(argv) > 1 else ".").resolve())
    except GitError as error:
        sys.stderr.write(f"noqa-check: {error}\n")
        return 2
    for line in lines:
        sys.stdout.write(line + "\n")
    return 1 if lines else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
