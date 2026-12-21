"""Gitleaks config helpers for supply-chain-check.py. Pack: supply-chain, rule sc-secrets. Not run on its own.

A repo opts into a rule the pack ships with `GITLEAKS_TEMPLATES=public-ipv4` in `.supply-chain-config`. The template is
`gitleaks-<name>.toml` next to this file. The run gets a copy of the repo's `.gitleaks.toml` (or of the default ruleset
when the repo has none) with each template rule appended, so the repo carries no copy of the rule. A repo that defines
a rule with the same id keeps its own.
"""
from __future__ import annotations

import re
from pathlib import Path


def wanted(root: Path) -> list[str]:
    """Names from the last `GITLEAKS_TEMPLATES=a,b` line of `.supply-chain-config`."""
    try:
        text = (root / ".supply-chain-config").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    values = [line.split("=", 1)[1] for line in text.splitlines() if re.match(r"\s*GITLEAKS_TEMPLATES\s*=", line)]
    return [name for name in re.split(r"[\s,]+", values[-1].strip()) if name] if values else []


def template_path(name: str) -> Path:
    return Path(__file__).resolve().parent / f"gitleaks-{name}.toml"


def unknown(wanted: list[str]) -> list[str]:
    return [name for name in wanted if not template_path(name).is_file()]


def effective_config(own: Path, wanted: list[str], work: Path) -> Path | None:
    """The repo's own config path, or a merged copy in `work` when templates are wanted, or None when there is nothing to pass."""
    known = [n for n in wanted if template_path(n).is_file()]
    if not known:
        return own if own.is_file() else None
    text = own.read_text(encoding="utf-8") if own.is_file() else "[extend]\nuseDefault = true\n"
    for name in known:
        rule = template_path(name).read_text(encoding="utf-8")
        rule_id = re.search(r'^id\s*=\s*"([^"]+)"', rule, re.M)
        if rule_id and re.search(rf'^id\s*=\s*"{re.escape(rule_id.group(1))}"', text, re.M):
            continue
        text += "\n" + rule
    merged = work / "merged-config"
    merged.write_text(text, encoding="utf-8")
    return merged
