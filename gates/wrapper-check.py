#!/usr/bin/env python3
"""Allow subprocess, pickle and urlopen calls only inside the repo's declared wrapper modules. Pack: python-uv, rule py-trusted-wrapper.

    python3 -I wrapper-check.py [ROOT]

ruff's S603 (subprocess), S301 (pickle) and S310 (urlopen) flag every call, even the one in a small wrapper that checks its
input. The pack turns those three rules off in ruff and runs this check in their place. The repo declares its wrappers in
pyproject.toml, one list of files per kind:

    [tool.python-uv.wrappers]
    subprocess = ["src/app/process.py"]
    pickle = ["src/app/cache_files.py"]
    url-open = ["src/app/http.py"]

A call to one of these APIs in any other module is a finding. A wrapper declared for one kind is not trusted for another.
`tests/` may call subprocess (as ruff's per-path ignore for S603 did) but not pickle or urlopen. A declared file that does
not exist, or a key or value of the wrong shape, is a finding too. No waiver file and no inline comment exist.
Exit codes: 0 clean, 1 findings, 2 cannot read pyproject.toml.
"""
from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

RULE = "py-trusted-wrapper"
SKIP_DIRS = {"node_modules", "vendor", "dist", "build", "__pycache__"}
KINDS = {
    "subprocess": [
        "subprocess.run", "subprocess.Popen", "subprocess.call", "subprocess.check_call", "subprocess.check_output",
        "subprocess.getoutput", "subprocess.getstatusoutput", "os.system", "os.popen",
        "asyncio.create_subprocess_exec", "asyncio.create_subprocess_shell",
    ],
    "pickle": [
        "pickle.load", "pickle.loads", "pickle.Unpickler", "_pickle.load", "_pickle.loads", "cPickle.load", "cPickle.loads",
        "dill.load", "dill.loads", "shelve.open", "pandas.read_pickle", "jsonpickle.decode",
    ],
    "url-open": [
        "urllib.request.urlopen", "urllib.request.urlretrieve", "urllib.request.Request", "urllib.request.URLopener",
        "urllib.request.FancyURLopener", "urllib.request.build_opener",
    ],
}
KIND_OF = {name: kind for kind, names in KINDS.items() for name in names}
TEST_KINDS = {"subprocess"}


class Finding(NamedTuple):
    where: str
    what: str
    hint: str

    def line(self) -> str:
        return f"{RULE} {self.where} {self.what}; fix: {self.hint}"


SECTION = re.compile(r"^\[tool\.python-uv\.wrappers\]\s*(?:#.*)?$\n(.*?)(?=^\[|\Z)", re.MULTILINE | re.DOTALL)
KEY = re.compile(r"^([A-Za-z0-9_-]+)\s*=\s*", re.MULTILINE)


def wrapper_table(text: str) -> dict[str, object]:
    """The `[tool.python-uv.wrappers]` table as key -> value. A string array is also a Python literal, so no TOML parser
    is needed (tomllib is missing on the Python 3.9 that macOS ships, and the gate runs on whatever python3 is on PATH)."""
    section = SECTION.search(text)
    if section is None:
        return {}
    body, keys = section.group(1), list(KEY.finditer(section.group(1)))
    table: dict[str, object] = {}
    for index, key in enumerate(keys):
        end = keys[index + 1].start() if index + 1 < len(keys) else len(body)
        try:
            table[key.group(1)] = ast.literal_eval(body[key.end():end].strip())
        except (ValueError, SyntaxError):
            table[key.group(1)] = None
    return table


def read_wrappers(root: Path, found: list[Finding]) -> dict[str, set[str]]:
    """The declared wrappers by kind, as sets of repo-relative paths. Shape errors go in `found`."""
    try:
        table = wrapper_table((root / "pyproject.toml").read_text(encoding="utf-8"))
    except OSError as error:
        sys.stderr.write(f"wrapper-check: cannot read pyproject.toml: {error}\n")
        sys.exit(2)
    wrappers: dict[str, set[str]] = {kind: set() for kind in KINDS}
    for key, value in table.items():
        if key not in KINDS:
            found.append(Finding("pyproject.toml", f"[tool.python-uv.wrappers] has an unknown key '{key}'", f"use one of: {', '.join(KINDS)}"))
        elif not (isinstance(value, list) and all(isinstance(item, str) for item in value)):
            found.append(Finding("pyproject.toml", f"[tool.python-uv.wrappers] {key} is not a list of file paths", f'write {key} = ["src/pkg/module.py"]'))
        else:
            wrappers[key] = set(value)
    return wrappers


def check_declared_files_exist(root: Path, wrappers: dict[str, set[str]], found: list[Finding]) -> None:
    for kind, paths in wrappers.items():
        for path in sorted(paths):
            if not (root / path).is_file():
                found.append(Finding("pyproject.toml", f"the {kind} wrapper {path} does not exist", "fix the path or remove it from [tool.python-uv.wrappers]"))


def python_files(root: Path) -> list[str]:
    git = subprocess.run(["git", "-C", str(root), "ls-files", "-co", "--exclude-standard", "*.py"], capture_output=True, text=True, timeout=60, check=False)
    paths = git.stdout.split() if git.returncode == 0 else [str(p.relative_to(root)) for p in root.rglob("*.py")]
    kept = [p for p in paths if not any(part.startswith(".") or part in SKIP_DIRS for part in Path(p).parts)]
    return sorted(kept)


def import_aliases(tree: ast.AST) -> dict[str, str]:
    """Local name -> dotted module path, for `import a.b`, `import a.b as c` and `from a import b as c`."""
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            aliases.update(import_names(node))
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            aliases.update({a.asname or a.name: f"{node.module}.{a.name}" for a in node.names})
    return aliases


def import_names(node: ast.Import) -> dict[str, str]:
    """`import a.b` binds `a`; `import a.b as c` binds `c` to `a.b`."""
    names = {}
    for alias in node.names:
        top = alias.name.split(".")[0]
        names[alias.asname or top] = alias.name if alias.asname else top
    return names


def dotted(node: ast.expr, aliases: dict[str, str]) -> str | None:
    """`sp.run` -> `subprocess.run` when sp is an alias; None when the expression is not a plain name chain."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name) or node.id not in aliases:
        return None
    return ".".join([aliases[node.id], *reversed(parts)])


def references(tree: ast.AST) -> list[tuple[int, str]]:
    """(line, qualified name) of every use of a watched API, called or passed as a value."""
    aliases = import_aliases(tree)
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Attribute, ast.Name)) and isinstance(node.ctx, ast.Load):
            name = dotted(node, aliases)
            if name in KIND_OF:
                hits.append((node.lineno, name))
    return hits


def in_tests(path: str) -> bool:
    return "tests" in Path(path).parts[:-1]


def check_file(root: Path, path: str, wrappers: dict[str, set[str]]) -> list[Finding]:
    try:
        tree = ast.parse((root / path).read_text(encoding="utf-8"), filename=path)
    except (SyntaxError, UnicodeDecodeError, OSError) as error:
        return [Finding(path, f"could not be parsed ({error.__class__.__name__})", "fix the syntax so the check can read it")]
    found = []
    for line, name in references(tree):
        kind = KIND_OF[name]
        if path in wrappers[kind] or (kind in TEST_KINDS and in_tests(path)):
            continue
        found.append(Finding(f"{path}:{line}", f"{name} is used outside the {kind} wrapper",
                             f"call it through the {kind} wrapper module, or declare this module under {kind} in [tool.python-uv.wrappers] if it is that wrapper"))
    return found


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else ".").resolve()
    found: list[Finding] = []
    wrappers = read_wrappers(root, found)
    check_declared_files_exist(root, wrappers, found)
    for path in python_files(root):
        found.extend(check_file(root, path, wrappers))
    for finding in found:
        print(finding.line())
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
