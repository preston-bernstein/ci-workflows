#!/usr/bin/env python3
"""Audit a repo's architecture record. Pack: architecture.

    architecture-check.py [ROOT] [--list-rules]

Reads ROOT/docs/architecture/layers.yaml and the decision records (ADRs) in ROOT/docs/architecture/adr/*.md, then scans
ROOT's source for vendor SDK imports and ROOT's manifests for unpinned dependencies. Needs PyYAML and Python 3.11+.
Exit 0 when clean, 1 with one line per failure: `RULE-ID path: message`.

layers.yaml:   layers: [{name, mark: build|adopt|buy, adr: <adr id>, sdk: <package>, import: <import name>, adapter: <path>}]
ADR (YAML front matter):   id, status (proposed|accepted|rejected|superseded), tool, reason, sources: [..], recheck: YYYY-MM-DD,
               custom_reason and alternative (build layers), supersedes, superseded_by,
               watch: {radar: {name, ring}, package: {registry, name, version}} (optional; read by scripts/architecture_watch.py)

Waive one rule for one path with a line in ROOT/.architecture-allow: `<rule-id> <path-glob> <reason>`. A line with no
reason is ignored, so the rule still runs.
"""
from __future__ import annotations

import ast
import fnmatch
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

import yaml

LAYERS = Path("docs/architecture/layers.yaml")
ADR_DIR = Path("docs/architecture/adr")
ALLOW = ".architecture-allow"
MARKS = {"build", "adopt", "buy"}
STATUSES = {"proposed", "accepted", "rejected", "superseded"}
RULES = {
    "arch-layers-file": "docs/architecture/layers.yaml exists and lists at least one layer",
    "arch-layer-mark": "every layer is marked build, adopt or buy",
    "arch-layer-name": "every layer has a name and no two layers share one",
    "arch-adopt-adr": "an adopt layer names an ADR that exists",
    "arch-build-adr": "a build layer names an ADR that exists",
    "arch-adr-parse": "every ADR file has readable YAML front matter",
    "arch-adr-fields": "every ADR has an id, a status, a reason, sources and a recheck date",
    "arch-adr-id": "no two ADRs share an id",
    "arch-build-reason": "the ADR of a build layer gives a reason for custom code",
    "arch-supersession": "a superseding ADR and the ADR it replaces name each other, and the old file stays",
    "arch-adapter-missing": "a layer that names an sdk names an adapter that exists",
    "arch-adapter-imports": "each vendor SDK is imported by one adapter and nowhere else",
    "arch-go-gap": "Go repos cannot be checked for the adapter rule: reported, never silent",
    "arch-pins": "every dependency in a manifest is one exact version",
    "arch-lock-frozen": "(gate script) a lockfile matches its manifest: uv lock --check, npm ci --dry-run, go mod verify",
}
# One fix hint per rule: a finding line reads `<rule> <path>: <what>; fix: <hint>`.
HINTS = {
    "arch-layers-file": "run /architect, or write docs/architecture/layers.yaml from templates/layers.example.yaml",
    "arch-layer-mark": "set the layer's `mark` to build, adopt or buy",
    "arch-layer-name": "give every layer one unique `name`",
    "arch-adopt-adr": "write the ADR the layer names under docs/adr/, or correct the id",
    "arch-build-adr": "write the ADR the layer names under docs/adr/, or correct the id",
    "arch-adr-parse": "fix the YAML front matter at the top of the ADR",
    "arch-adr-fields": "fill the missing ADR fields (id, status, reason, sources, recheck)",
    "arch-adr-id": "give each ADR its own id",
    "arch-build-reason": "state in the ADR why custom code is needed, with sources",
    "arch-supersession": "name the other ADR in `supersedes` and `superseded_by`, and keep the old file",
    "arch-adapter-missing": "create the adapter file the layer names, or correct the path",
    "arch-adapter-imports": "move the vendor SDK import into the layer's one adapter",
    "arch-go-gap": "check Go imports by hand until the gate reads Go",
    "arch-pins": "pin the dependency to one exact version (==x.y.z in Python, x.y.z in package.json)",
    "arch-lock-frozen": "regenerate the lockfile so it matches the manifest, then commit both",
}
SKIP_DIRS = {"node_modules", "vendor", "venv", "dist", "build", "__pycache__", "site-packages", "target"}
PY_EXT = {".py"}
JS_EXT = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}
FRONT = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?", re.S)
EXACT_PY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[^\]]*\])?\s*==\s*[0-9][A-Za-z0-9._+!-]*\s*(;.*)?$")
EXACT_NPM = re.compile(r"^\d+\.\d+\.\d+([-+][0-9A-Za-z.+-]+)?$")
LOCAL_NPM = ("file:", "link:", "workspace:", "git+", "github:", "http:", "https:", "npm:")
JS_IMPORT = [re.compile(p) for p in (r"""from\s+['"]([^'"]+)['"]""", r"""import\s+['"]([^'"]+)['"]""",
                                     r"""require\(\s*['"]([^'"]+)['"]\s*\)""", r"""import\(\s*['"]([^'"]+)['"]\s*\)""")]


class Report:
    def __init__(self, root: Path):
        self.root = root
        self.lines: list[tuple[str, str, str]] = []
        self.allow = self._load_allow()

    def _load_allow(self):
        out = []
        try:
            text = (self.root / ALLOW).read_text()
        except OSError:
            return out
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(None, 2)
            if len(parts) == 3 and parts[2].strip():
                out.append((parts[0], parts[1]))
        return out

    def add(self, rule: str, path: str, message: str) -> None:
        if any(r == rule and fnmatch.fnmatchcase(path, g) for r, g in self.allow):
            return
        self.lines.append((rule, path, message))


def as_date(value):
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def text_field(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def load_layers(root: Path, rep: Report) -> list[dict]:
    path = str(LAYERS)
    try:
        data = yaml.safe_load((root / LAYERS).read_text())
    except OSError:
        rep.add("arch-layers-file", path, "file is missing; run /architect or write it by hand")
        return []
    except yaml.YAMLError as exc:
        rep.add("arch-layers-file", path, f"cannot be parsed: {str(exc).splitlines()[0]}")
        return []
    layers = data.get("layers") if isinstance(data, dict) else None
    if not isinstance(layers, list) or not layers or not all(isinstance(x, dict) for x in layers):
        rep.add("arch-layers-file", path, "must be a mapping with a non-empty `layers` list of mappings")
        return []
    return layers


def load_adrs(root: Path, rep: Report) -> dict[str, dict]:
    adrs: dict[str, dict] = {}
    base = root / ADR_DIR
    if not base.is_dir():
        return adrs
    for f in sorted(base.rglob("*.md")):
        rel = str(f.relative_to(root))
        m = FRONT.match(f.read_text(errors="replace"))
        try:
            meta = yaml.safe_load(m.group(1)) if m else None
        except yaml.YAMLError as exc:
            rep.add("arch-adr-parse", rel, f"front matter cannot be parsed: {str(exc).splitlines()[0]}")
            continue
        if not isinstance(meta, dict):
            rep.add("arch-adr-parse", rel, "needs YAML front matter between two --- lines")
            continue
        meta["_path"] = rel
        aid = str(meta.get("id", "")).strip()
        if not aid:
            rep.add("arch-adr-id", rel, "has no id")
            continue
        if aid in adrs:
            rep.add("arch-adr-id", rel, f"id {aid} is also used by {adrs[aid]['_path']}")
            continue
        adrs[aid] = meta
    return adrs


def check_adr_fields(adrs: dict[str, dict], rep: Report) -> None:
    for aid, a in adrs.items():
        missing = []
        if str(a.get("status", "")) not in STATUSES:
            missing.append(f"status (one of {', '.join(sorted(STATUSES))})")
        if not text_field(a.get("reason")):
            missing.append("reason")
        sources = a.get("sources")
        if not (isinstance(sources, list) and sources and all(text_field(s) for s in sources)):
            missing.append("sources (a non-empty list)")
        if as_date(a.get("recheck")) is None:
            missing.append("recheck (a date, YYYY-MM-DD)")
        if missing:
            rep.add("arch-adr-fields", a["_path"], f"ADR {aid} lacks: {'; '.join(missing)}")


def _check_layer_name(i: int, layer: dict, seen: set[str], rep: Report) -> str:
    path = str(LAYERS)
    name = text_field(layer.get("name"))
    label = name or f"#{i + 1}"
    if not name:
        rep.add("arch-layer-name", path, f"layer {label} has no name")
    elif name in seen:
        rep.add("arch-layer-name", path, f"two layers are named {name}")
    seen.add(name)
    return label


def _check_layer_adr(layer: dict, label: str, adrs: dict[str, dict], rep: Report) -> None:
    path = str(LAYERS)
    mark = layer.get("mark")
    rule = "arch-adopt-adr" if mark == "adopt" else "arch-build-adr"
    adr_id = str(layer.get("adr", "")).strip()
    if not adr_id:
        rep.add(rule, path, f"{mark} layer {label} names no ADR")
        return
    adr = adrs.get(adr_id)
    if adr is None:
        rep.add(rule, path, f"{mark} layer {label} names ADR {adr_id}, which does not exist")
        return
    if mark == "build" and not text_field(adr.get("custom_reason")):
        rep.add("arch-build-reason", adr["_path"], f"ADR {adr_id} for build layer {label} has no custom_reason")
    if str(adr.get("status")) == "superseded":
        rep.add("arch-supersession", path, f"layer {label} names superseded ADR {adr_id}; "
                f"point it at {adr.get('superseded_by') or 'the ADR that replaced it'}")


def check_layers(layers: list[dict], adrs: dict[str, dict], rep: Report) -> None:
    path = str(LAYERS)
    seen: set[str] = set()
    for i, layer in enumerate(layers):
        label = _check_layer_name(i, layer, seen, rep)
        mark = layer.get("mark")
        if mark not in MARKS:
            rep.add("arch-layer-mark", path, f"layer {label} needs mark: build, adopt or buy (got {mark!r})")
            continue
        if mark in ("adopt", "build"):
            _check_layer_adr(layer, label, adrs, rep)


def _check_replaces(aid: str, a: dict, adrs: dict[str, dict], rep: Report) -> None:
    old_id = str(a.get("supersedes", "")).strip()
    if not old_id:
        return
    old = adrs.get(old_id)
    if old is None:
        rep.add("arch-supersession", a["_path"], f"ADR {aid} supersedes {old_id}, which does not exist")
        return
    if str(old.get("status")) != "superseded":
        rep.add("arch-supersession", old["_path"], f"ADR {old_id} is replaced by {aid} but its status is not superseded")
    if str(old.get("superseded_by", "")).strip() != aid:
        rep.add("arch-supersession", old["_path"], f"ADR {old_id} is replaced by {aid} but has no superseded_by: {aid}")


def _check_replaced_by(aid: str, a: dict, adrs: dict[str, dict], rep: Report) -> None:
    new_id = str(a.get("superseded_by", "")).strip()
    if not new_id:
        if str(a.get("status")) == "superseded":
            rep.add("arch-supersession", a["_path"], f"ADR {aid} is superseded but names no superseded_by")
        return
    new = adrs.get(new_id)
    if new is None:
        rep.add("arch-supersession", a["_path"], f"ADR {aid} names superseded_by {new_id}, which does not exist")
        return
    if str(new.get("supersedes", "")).strip() != aid:
        rep.add("arch-supersession", new["_path"], f"ADR {aid} says {new_id} replaced it but {new_id} has no supersedes: {aid}")
    if str(a.get("status")) != "superseded":
        rep.add("arch-supersession", a["_path"], f"ADR {aid} has superseded_by but its status is not superseded")


def check_supersession(adrs: dict[str, dict], rep: Report) -> None:
    for aid, a in adrs.items():
        _check_replaces(aid, a, adrs, rep)
        _check_replaced_by(aid, a, adrs, rep)


def walk_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS)
        for name in sorted(filenames):
            yield Path(dirpath) / name


def is_test_file(rel: Path) -> bool:
    parts = set(rel.parts[:-1])
    n = rel.name
    return bool(parts & {"tests", "test", "__tests__"}) or n.startswith("test_") or n.endswith(("_test.py", ".test.ts", ".test.js", ".spec.ts", ".spec.js", ".test.tsx", ".spec.tsx"))


def python_imports(text: str) -> set[str]:
    names: set[str] = set()
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        for m in re.finditer(r"^\s*(?:from\s+([\w.]+)\s+import|import\s+([\w.]+))", text, re.M):
            names.add((m.group(1) or m.group(2)).split(".")[0])
        return names
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def js_imports(text: str) -> set[str]:
    return {m.group(1) for rx in JS_IMPORT for m in rx.finditer(text)}


def inside(rel: str, adapter: str) -> bool:
    a = adapter.strip("/")
    return rel == a or rel.startswith(a + "/")


def _group_sdk_layers(root: Path, sdk_layers: list[dict], rep: Report) -> dict[str, list[dict]]:
    path = str(LAYERS)
    by_sdk: dict[str, list[dict]] = {}
    for layer in sdk_layers:
        label = text_field(layer.get("name")) or "?"
        adapter = text_field(layer.get("adapter"))
        if not adapter:
            rep.add("arch-adapter-missing", path, f"layer {label} names sdk {layer['sdk']} but no adapter")
        elif not (root / adapter).exists():
            rep.add("arch-adapter-missing", path, f"layer {label} adapter {adapter} does not exist")
        by_sdk.setdefault(str(layer["sdk"]).lower(), []).append(layer)
    return by_sdk


def _adapters_by_sdk(by_sdk: dict[str, list[dict]], rep: Report) -> dict[str, set[str]]:
    path = str(LAYERS)
    adapters_of: dict[str, set[str]] = {}
    for sdk, group in by_sdk.items():
        adapters = {text_field(x.get("adapter")) for x in group if text_field(x.get("adapter"))}
        adapters_of[sdk] = adapters
        if len(adapters) > 1:
            rep.add("arch-adapter-imports", path, f"sdk {sdk} has more than one adapter: {', '.join(sorted(adapters))}")
    return adapters_of


def _wanted_imports(by_sdk: dict[str, list[dict]]) -> dict[str, tuple[str, str]]:
    wanted: dict[str, tuple[str, str]] = {}
    for sdk, group in by_sdk.items():
        name = text_field(group[0].get("import")) or None
        wanted[sdk] = (name or sdk.replace("-", "_"), name or str(group[0]["sdk"]))
    return wanted


def _import_hits(suffix: str, text: str, wanted: dict[str, tuple[str, str]]) -> set[str]:
    if suffix in PY_EXT:
        found = python_imports(text)
        return {sdk for sdk, (py, _) in wanted.items() if py in found}
    specs = js_imports(text)
    return {sdk for sdk, (_, js) in wanted.items() if any(s == js or s.startswith(js + "/") for s in specs)}


def _scan_adapter_imports(root: Path, wanted: dict, adapters_of: dict, rep: Report) -> None:
    for f in walk_files(root):
        rel = f.relative_to(root)
        if f.suffix not in PY_EXT | JS_EXT or is_test_file(rel):
            continue
        text = f.read_text(errors="replace")
        relname = str(rel)
        for sdk in sorted(_import_hits(f.suffix, text, wanted)):
            if not any(inside(relname, a) for a in adapters_of[sdk]):
                rep.add("arch-adapter-imports", relname, f"imports sdk {sdk} outside its adapter ({', '.join(sorted(adapters_of[sdk])) or 'none named'})")


def check_adapters(root: Path, layers: list[dict], rep: Report) -> None:
    sdk_layers = [x for x in layers if text_field(x.get("sdk"))]
    if not sdk_layers:
        return
    if any(f.name == "go.mod" for f in walk_files(root)):
        rep.add("arch-go-gap", "go.mod", "adapter rule not enforced for Go; review each SDK import by hand")
    by_sdk = _group_sdk_layers(root, sdk_layers, rep)
    adapters_of = _adapters_by_sdk(by_sdk, rep)
    wanted = _wanted_imports(by_sdk)
    _scan_adapter_imports(root, wanted, adapters_of, rep)


def py_requirement_ok(spec: str) -> bool:
    spec = spec.strip()
    if " @ " in spec or spec.startswith(("git+", "http://", "https://")):
        return True
    return bool(EXACT_PY.match(spec)) and not re.search(r"==\s*[^;\s]*\*", spec)


def _project_specs(data: dict) -> list[str]:
    specs: list[str] = list((data.get("project") or {}).get("dependencies") or [])
    for group in ((data.get("project") or {}).get("optional-dependencies") or {}).values():
        specs += list(group)
    return specs


def _pyproject_specs(data: dict) -> list[str]:
    specs = _project_specs(data)
    for group in (data.get("dependency-groups") or {}).values():
        specs += [g for g in group if isinstance(g, str)]
    specs += list(((data.get("tool") or {}).get("uv") or {}).get("dev-dependencies") or [])
    return specs


def _check_pyproject_pins(f: Path, rel: str, rep: Report, tomllib) -> None:
    try:
        data = tomllib.loads(f.read_text())
    except (tomllib.TOMLDecodeError, OSError):
        rep.add("arch-pins", rel, "cannot be parsed")
        return
    for spec in _pyproject_specs(data):
        if not py_requirement_ok(spec):
            rep.add("arch-pins", rel, f"{spec.strip()} is not one exact version (use ==x.y.z)")


def _check_requirements_pins(f: Path, rel: str, rep: Report) -> None:
    for line in f.read_text(errors="replace").splitlines():
        line = line.split(" --hash")[0].rstrip("\\ ").split(" #")[0].strip()
        if not line or line.startswith(("#", "-")):
            continue
        if not py_requirement_ok(line):
            rep.add("arch-pins", rel, f"{line} is not one exact version (use ==x.y.z)")


def _check_package_json_pins(f: Path, rel: str, rep: Report) -> None:
    try:
        data = json.loads(f.read_text())
    except (json.JSONDecodeError, OSError):
        rep.add("arch-pins", rel, "cannot be parsed")
        return
    for key in ("dependencies", "devDependencies", "optionalDependencies"):
        for name, version in (data.get(key) or {}).items():
            v = str(version).strip()
            if not (EXACT_NPM.match(v) or v.startswith(LOCAL_NPM)):
                rep.add("arch-pins", rel, f"{name}@{v} in {key} is not one exact version")


def check_pins(root: Path, rep: Report) -> None:
    try:
        import tomllib
    except ImportError:
        rep.add("arch-pins", "pyproject.toml", "needs Python 3.11+ (tomllib) to read manifests")
        return
    for f in walk_files(root):
        rel = str(f.relative_to(root))
        if f.name == "pyproject.toml":
            _check_pyproject_pins(f, rel, rep, tomllib)
        elif re.fullmatch(r"requirements[\w.-]*\.txt", f.name):
            _check_requirements_pins(f, rel, rep)
        elif f.name == "package.json":
            _check_package_json_pins(f, rel, rep)


def run(root: Path) -> Report:
    rep = Report(root)
    layers = load_layers(root, rep)
    adrs = load_adrs(root, rep)
    check_adr_fields(adrs, rep)
    check_supersession(adrs, rep)
    if layers:
        check_layers(layers, adrs, rep)
        check_adapters(root, layers, rep)
    check_pins(root, rep)
    return rep


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--list-rules" in args:
        for rid, text in RULES.items():
            print(f"{rid}: {text}")
        return 0
    root = Path(args[0] if args else ".").resolve()
    rep = run(root)
    for rule, path, message in rep.lines:
        print(f"{rule} {path}: {message}; fix: {HINTS[rule]}")
    return 1 if rep.lines else 0


if __name__ == "__main__":
    sys.exit(main())
