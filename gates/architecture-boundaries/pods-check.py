#!/usr/bin/env python3
"""Audit an estate's pod manifest. Pack: architecture-boundaries.

    pods-check.py [ROOT] [--today YYYY-MM-DD]

Reads ROOT/docs/architecture/pods.yaml. Needs PyYAML. Exit 0 when clean, 1 with one line per problem, 2 when the
manifest cannot be parsed.

Checks (each line starts with the rule id):
  pods-manifest        the manifest exists, lists at least one pod, and no two pods share an id
  pod-purpose-owner    every pod has an owner and a purpose of one sentence (at most 200 characters)
  pod-decision-record  every pod's `decision` names an existing file (its ADR), relative to ROOT
  link-endpoints       every link joins two different, known pods
  link-mode-pattern    every link has an interaction mode and a context-map pattern from the fixed lists
  link-end-date        a collaboration or facilitating link has an `until` date that has not passed
  review-cadence       `reviewed` is a date no more than 90 days before today

Waive one rule for the whole manifest with a `waive:` list of "<rule-id>: <reason>" lines. A line with no reason
is ignored, so the rule still runs.
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import date
from pathlib import Path

MANIFEST = Path("docs/architecture/pods.yaml")
MODES = {"collaboration", "x-as-a-service", "facilitating"}
TIMED_MODES = {"collaboration", "facilitating"}
PATTERNS = {"partnership", "shared-kernel", "customer-supplier", "conformist", "open-host-service",
            "anticorruption-layer", "published-language"}
RULES = {"pods-manifest", "pod-purpose-owner", "pod-decision-record", "link-endpoints", "link-mode-pattern",
         "link-end-date", "review-cadence"}
# One fix hint per rule: a finding line reads `<rule> <path> <what>; fix: <hint>`.
HINTS = {
    "pods-manifest": "write docs/architecture/pods.yaml from templates/pods.example.yaml, with one entry per pod",
    "pod-purpose-owner": "give the pod a purpose and an owner",
    "pod-decision-record": "write the decision record the pod names, or correct the path",
    "link-endpoints": "name two different pods that are listed under `pods`",
    "link-mode-pattern": "use a mode and a pattern from the lists in the message",
    "link-end-date": "set `until` to a future YYYY-MM-DD, or change the mode",
    "review-cadence": "review the boundaries, then set `reviewed` to today (YYYY-MM-DD)",
}
MAX_REVIEW_AGE_DAYS = 90
MAX_PURPOSE = 200
SENTENCE_END = re.compile(r"[.!?](\s+|$)")


def as_date(value):
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def waived(data) -> set[str]:
    out = set()
    for line in data.get("waive") or []:
        rule, _, reason = str(line).partition(":")
        if rule.strip() in RULES and reason.strip():
            out.add(rule.strip())
    return out


def _purpose_problems(pod: dict, pid: str) -> list[tuple[str, str]]:
    problems: list[tuple[str, str]] = []
    for field in ("owner", "purpose"):
        if not str(pod.get(field) or "").strip():
            problems.append(("pod-purpose-owner", f"pod {pid}: missing {field}"))
    purpose = str(pod.get("purpose") or "").strip()
    if purpose and (len(SENTENCE_END.findall(purpose)) > 1 or len(purpose) > MAX_PURPOSE):
        problems.append(("pod-purpose-owner",
                         f"pod {pid}: purpose must be one sentence of at most {MAX_PURPOSE} characters"))
    return problems


def _pod_problems(root: Path, pod: dict, pid: str) -> list[tuple[str, str]]:
    problems = _purpose_problems(pod, pid)
    decision = str(pod.get("decision") or "").strip()
    if not decision or not (root / decision).is_file():
        problems.append(("pod-decision-record", f"pod {pid}: decision file {decision or '(none)'} does not exist"))
    return problems


def _audit_pods(root: Path, pods: list, problems: list) -> dict[str, int]:
    ids: dict[str, int] = {}
    for i, pod in enumerate(pods):
        pod = pod if isinstance(pod, dict) else {}
        pid = str(pod.get("id") or f"pods[{i}]")
        ids[pid] = ids.get(pid, 0) + 1
        problems.extend(_pod_problems(root, pod, pid))
    for pid, count in ids.items():
        if count > 1:
            problems.append(("pods-manifest", f"duplicate pod id {pid}"))
    return ids


def _link_end_problems(link: dict, label: str, today: date) -> list[tuple[str, str]]:
    mode = link.get("mode")
    if mode not in TIMED_MODES:
        return []
    until = as_date(link.get("until"))
    if until is None:
        return [("link-end-date", f"{label}: {mode} needs an `until` date (YYYY-MM-DD)")]
    if until < today:
        return [("link-end-date", f"{label}: {mode} ended {until}; renew it or change the mode")]
    return []


def _link_problems(link: dict, ids: dict, today: date) -> list[tuple[str, str]]:
    problems: list[tuple[str, str]] = []
    src, dst = link.get("from"), link.get("to")
    label = f"link {src}->{dst}"
    for end in (src, dst):
        if end not in ids:
            problems.append(("link-endpoints", f"{label}: unknown pod {end}"))
    if src is not None and src == dst:
        problems.append(("link-endpoints", f"{label}: a pod cannot link to itself"))
    mode, pattern = link.get("mode"), link.get("pattern")
    if mode not in MODES:
        problems.append(("link-mode-pattern", f"{label}: mode {mode!r} is not one of {sorted(MODES)}"))
    if pattern not in PATTERNS:
        problems.append(("link-mode-pattern", f"{label}: pattern {pattern!r} is not one of {sorted(PATTERNS)}"))
    problems.extend(_link_end_problems(link, label, today))
    return problems


def _review_problems(data: dict, today: date) -> list[tuple[str, str]]:
    reviewed = as_date(data.get("reviewed"))
    if reviewed is None:
        return [("review-cadence", "`reviewed` is missing or not a date")]
    if (today - reviewed).days > MAX_REVIEW_AGE_DAYS:
        return [("review-cadence", f"last reviewed {reviewed}; review the boundaries again")]
    return []


def audit(root: Path, today: date) -> list[tuple[str, str]]:
    path = root / MANIFEST
    if not path.is_file():
        return [("pods-manifest", f"{MANIFEST} not found")]
    import yaml
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict):
        return [("pods-manifest", "manifest must be a mapping with `pods`")]
    problems: list[tuple[str, str]] = []

    pods = data.get("pods") or []
    if not pods:
        problems.append(("pods-manifest", "`pods` is empty; list at least one pod"))
    ids = _audit_pods(root, pods, problems)

    for link in data.get("links") or []:
        link = link if isinstance(link, dict) else {}
        problems.extend(_link_problems(link, ids, today))

    problems.extend(_review_problems(data, today))

    skip = waived(data)
    return [p for p in problems if p[0] not in skip]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("root", nargs="?", default=".")
    parser.add_argument("--today", default=None, help="YYYY-MM-DD, for tests")
    args = parser.parse_args(argv)
    today = as_date(args.today) if args.today else date.today()
    try:
        problems = audit(Path(args.root), today)
    except Exception as exc:  # unparseable YAML or wrong shape
        print(f"{MANIFEST}: cannot parse: {exc}", file=sys.stderr)
        return 2
    for rule, msg in problems:
        print(f"{rule} {MANIFEST} {msg}; fix: {HINTS[rule]}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
