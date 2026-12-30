#!/usr/bin/env python3
"""Write `.license-manifest.json`, the license list that sc-licenses reads for lockfiles with no license data. Pack: supply-chain.

    supply-chain-licenses.py uv|yarn|pnpm|go|npm [ROOT]

Run it after the dependencies are installed (`uv sync --all-groups --frozen`, `yarn install --immutable`,
`pnpm install --frozen-lockfile`, `go mod download`, `npm ci`). `npm` lists only the packages that package-lock.json has
no license field for (the lockfile covers the rest), and reads them from `node_modules/<path>` like yarn. It lists every package in the lockfile and reads its license
from the installed copy: uv from the package metadata in `.venv/lib/python*/site-packages`, yarn from every
`node_modules/**/<name>/package.json` (nested copies by exact version), pnpm from `node_modules/.pnpm`, go from the
LICENSE file in the module cache (`go env GOMODCACHE`).

The license comes from, in order: the package's SPDX field, its license text (MIT, Apache-2.0, BSD-2/3, ISC, MPL-2.0,
Unlicense, Zlib), then the classifiers. An optional platform binary with no license of its own takes the license of
the package that pins it in `optionalDependencies`. A dual license written "X and Y" is an OR when the package's own
description says to choose one, else an AND.

Three steps use the network, and only for a package that is locked but not installed on this machine. A uv package
(a Windows-only dependency, say) is read from its locked wheel or sdist, and the download must match the sha256 in
uv.lock or it is thrown away. A yarn or pnpm package (a wasm fallback, say) is read from the npm registry's record of
that exact name and version (`SC_NPM_REGISTRY` changes the registry). A go module that is not in the module cache is
read from the Go proxy (`SC_GO_PROXY`), and the zip must match the `h1:` hash in go.sum. The gate itself is always offline.

A uv package that ships no code (its files, dist-info aside, are only .py files with no statement: empty, or comments and
docstrings) has nothing to license: it is written as `NONE` and listed under `empty`, and the gate passes it in every
DISTRIBUTION mode. One import, re-export, statement or non-.py file (data included) keeps it `UNKNOWN`.
A package whose license still cannot be read is written as `UNKNOWN`: the gate then fails on it. It never guesses.
The manifest also lists, under `dev`, the packages that only dev dependencies reach (supply-chain-scope.py works that
out from the lockfile): sc-licenses lets those carry LGPL-2.1 or LGPL-3.0 too, never GPL or AGPL.
Commit the manifest with the lockfile. supply-chain-check.py compares it with the lockfile on every run, so a package
added, removed or bumped without regenerating it is a finding.

Exit 0 written, 2 not set up (no lockfile, or no installed environment). Standard library only.
"""
from __future__ import annotations

import ast
import base64
import email
import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from collections.abc import Callable, Iterable
from importlib import metadata
from pathlib import Path

HERE = Path(__file__).resolve().parent
UNKNOWN = "UNKNOWN"
EMPTY = "NONE"     # a package with no code: nothing to license
LOCKS = {"uv": "uv.lock", "yarn": "yarn.lock", "pnpm": "pnpm-lock.yaml", "go": "go.sum", "npm": "package-lock.json"}
# License names seen in package metadata, mapped to SPDX. A name not listed stays as written and so fails the gate.
ALIASES = {
    "mit": "MIT", "mit license": "MIT", "apache 2.0": "Apache-2.0", "apache-2.0": "Apache-2.0", "apache 2": "Apache-2.0",
    "apache license 2.0": "Apache-2.0", "apache license, version 2.0": "Apache-2.0", "apache software license": "Apache-2.0",
    "apache license version 2.0": "Apache-2.0", "bsd-3-clause": "BSD-3-Clause", "bsd 3-clause": "BSD-3-Clause",
    "bsd 3-clause license": "BSD-3-Clause", "new bsd license": "BSD-3-Clause", "bsd-2-clause": "BSD-2-Clause",
    "bsd 2-clause": "BSD-2-Clause", "bsd 2-clause license": "BSD-2-Clause", "simplified bsd license": "BSD-2-Clause", "isc": "ISC", "isc license": "ISC", "isc license (iscl)": "ISC",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0", "mpl-2.0": "MPL-2.0", "mplv2.0": "MPL-2.0", "mplv2": "MPL-2.0", "mpl 2.0": "MPL-2.0", "the unlicense (unlicense)": "Unlicense",
    "python software foundation license": "Python-2.0", "psf-2.0": "Python-2.0",
    "gnu general public license v3 (gplv3)": "GPL-3.0-only", "gnu general public license v2 (gplv2)": "GPL-2.0-only",
    "gnu lesser general public license v3 (lgplv3)": "LGPL-3.0-only", "gnu affero general public license v3": "AGPL-3.0-only",
    "freebsd": "BSD-2-Clause", "lgplv3+": "LGPL-3.0-or-later", "lgplv3": "LGPL-3.0-only", "apache2": "Apache-2.0", "zlib": "Zlib",
    "gnu general public license v2 or later (gplv2+)": "GPL-2.0-or-later", "gnu general public license v3 or later (gplv3+)": "GPL-3.0-or-later",
    "gnu lesser general public license v2 (lgplv2)": "LGPL-2.0-only", "gnu lesser general public license v2 or later (lgplv2+)": "LGPL-2.0-or-later",
    "gnu lesser general public license v3 or later (lgplv3+)": "LGPL-3.0-or-later",
    "gnu affero general public license v3 (agplv3)": "AGPL-3.0-only", "gnu affero general public license v3 or later (agplv3+)": "AGPL-3.0-or-later",    # ebooklib, pymupdf4llm, pymupdf-layout
    "gplv2": "GPL-2.0-only", "gplv2+": "GPL-2.0-or-later", "gplv3": "GPL-3.0-only", "gplv3+": "GPL-3.0-or-later",
    "lgplv2": "LGPL-2.0-only", "lgplv2+": "LGPL-2.0-or-later", "lgplv2.1": "LGPL-2.1-only", "lgplv2.1+": "LGPL-2.1-or-later",
    "agplv3": "AGPL-3.0-only", "agplv3+": "AGPL-3.0-or-later",
    "dual licensed - gnu affero gpl 3.0 or artifex commercial license": "AGPL-3.0-only OR LicenseRef-Artifex-Commercial",   # pymupdf: the OR lets the AGPL side count
}
CHOICE_WORDS = ("choose the one", "you may choose", "you can choose", "at your option", "your choice", "choose either")
AMBIGUOUS = frozenset({"bsd", "bsd license", "gpl", "lgpl", "apache", "apache license"})    # no version or clause: read the text
MIT_TEXT = "permission is hereby granted, free of charge"
FREE_TEXTS = {      # a phrase that only one license's text has, and its SPDX id
    "with or without fee is hereby granted, provided that the above copyright notice and this permission notice appear in all copies": "ISC",
    "mozilla public license, version 2.0": "MPL-2.0",
    "this is free and unencumbered software released into the public domain": "Unlicense",
    "altered source versions must be plainly marked as such": "Zlib",
}
JOINER = re.compile(r"\s+(and|or)\s+", re.I)
LICENSE_FILE = re.compile(r"^(licen[cs]e|copying|unlicense)", re.I)
WANTED_IN_ARCHIVE = re.compile(r"(?:^|/)(?:METADATA|PKG-INFO|licen[cs]e[^/]*|copying[^/]*)$", re.I)
MAX_MEMBER = 200_000
FETCH_SCHEMES = ("https://", "file://")
NPM_REGISTRY = "https://registry.npmjs.org"
GO_PROXY = "https://proxy.golang.org"
MAX_ZIP = 200_000_000
MAX_JSON = 2_000_000
PNPM_STORE = "node_modules/.pnpm"
LICENSE_FILE_START = 3000       # characters of a license text that the matcher reads: the package's own license comes first
SPDX_ID = re.compile(r"^[(\s]*[A-Za-z0-9.+-]+(?:\s+(?:AND|OR|WITH)\s+[A-Za-z0-9.+-]+|\s*[()]\s*)*$")


def load_sibling(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_check_module():
    return load_sibling("supply_chain_check", "supply-chain-check.py")


def spdx_from_text(text: str) -> str:
    """One license string as SPDX: an alias, an id as written, the MIT text, or UNKNOWN. A long text is never guessed."""
    text = " ".join(text.split())
    if text.lower() in AMBIGUOUS or text.lower() == EMPTY.lower():
        return UNKNOWN
    if ALIASES.get(text.lower()):
        return ALIASES[text.lower()]
    if text.lower().startswith(MIT_TEXT):
        return "MIT"
    if text and len(text) <= 60 and SPDX_ID.match(text):
        return text
    return UNKNOWN


def squash(text: str) -> str:
    """Lower case, with every run of punctuation and spaces as one space, so a heading's commas, dashes and quotes never decide a match."""
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def apache_in(head: str) -> str:
    return "Apache-2.0" if "apache license" in head and "version 2 0" in head else ""


def mit_in(head: str) -> str:
    return "MIT" if squash(MIT_TEXT) in head and "the software is provided as is" in head else ""


def bsd_in(head: str) -> str:
    if "redistributions of source code must retain" not in head or "redistributions in binary form must reproduce" not in head:
        return ""
    return "BSD-3-Clause" if "neither the name" in head or "may be used to endorse" in head else "BSD-2-Clause"


def other_in(head: str) -> str:
    return next((spdx for phrase, spdx in FREE_TEXTS.items() if squash(phrase) in head), "")


def spdx_from_license_text(text: str) -> str:
    """Match the start of a license text against known wording. Two licenses in one file (MIT and Apache) are an AND."""
    head = squash(text[:LICENSE_FILE_START])
    found = [spdx for spdx in (apache_in(head), mit_in(head), bsd_in(head), other_in(head)) if spdx]
    return " AND ".join(found) if found else UNKNOWN


def spdx_compound(text: str, description: str) -> str:
    """"FreeBSD and LGPLv3+" as SPDX: OR when the description says to choose one, else AND. UNKNOWN if a part is not known."""
    parts = JOINER.split(text.strip())
    names, joiners = parts[0::2], {word.lower() for word in parts[1::2]}
    if len(names) < 2 or len(joiners) != 1:
        return UNKNOWN
    ids = [spdx_from_text(name.strip(" ()")) for name in names]
    if UNKNOWN in ids:
        return UNKNOWN
    chosen = joiners == {"or"} or any(words in description.lower() for words in CHOICE_WORDS)
    return f" {'OR' if chosen else 'AND'} ".join(ids)


def license_file_text(dist) -> str:
    """The text of the first License-File the package ships (its own license), or an empty string."""
    for name in dist.metadata.get_all("License-File") or []:
        for candidate in (f"licenses/{name}", name):
            text = dist.read_text(candidate)
            if text:
                return text
    return ""


def classifier_licenses(classifiers: list[str]) -> list[str]:
    return [c.split("::")[-1].strip() for c in classifiers if c.startswith("License :: OSI Approved :: ")]


def first_known(candidates) -> str:
    """The first candidate that is not UNKNOWN, else UNKNOWN. Candidates are callables, so later ones run only if needed."""
    for candidate in candidates:
        found = candidate()
        if found != UNKNOWN:
            return found
    return UNKNOWN


def license_from_classifiers(meta) -> str:
    mapped = [ALIASES.get(name.lower(), UNKNOWN) for name in classifier_licenses(meta.get_all("Classifier") or [])]
    return " AND ".join(dict.fromkeys(mapped)) if mapped and UNKNOWN not in mapped else UNKNOWN


def description_of(meta) -> str:
    """The long description (the README) of a package's metadata; importlib moves the message body into `json`."""
    body = meta.get_payload()
    described = getattr(meta, "json", {}).get("description")
    return next((text for text in (body, described) if isinstance(text, str) and text), "")


def license_from_metadata(meta, texts: Callable[[], Iterable[str]]) -> str:
    """PEP 639 License-Expression, else the License field, else a license text, else the classifiers."""
    field = meta.get("License") or ""
    description = description_of(meta)
    return first_known([
        lambda: spdx_from_text(meta.get("License-Expression") or ""),
        lambda: spdx_from_text(field),
        lambda: spdx_from_license_text(field),
        lambda: spdx_compound(field, description),
        lambda: first_known([lambda t=t: spdx_from_license_text(t) for t in texts()]),
        lambda: license_from_classifiers(meta),
    ])


def source_is_empty(text: str) -> bool:
    """True for Python source with no statement: empty, or only comments and docstrings. Source that does not parse is not empty."""
    try:
        body = ast.parse(text).body
    except (SyntaxError, ValueError):
        return False
    return all(isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str) for node in body)


def ships_no_code(files: Iterable[tuple[str, Callable[[], str]]]) -> bool:
    """True when every file (name, reader), dist-info and bytecode caches aside, is a .py file with no statement. Any other file, data included, is code or content."""
    for name, read in files:
        parts = name.split("/")
        if any(part.endswith("dist-info") or part == "__pycache__" for part in parts):
            continue
        if not name.endswith(".py"):
            return False
        try:
            text = read()
        except (OSError, KeyError):
            return False
        if not source_is_empty(text):
            return False
    return True


def dist_ships_no_code(dist) -> bool:
    """A package installed with a RECORD that lists no file but empty .py files. No RECORD means it cannot be shown."""
    listed = dist.files
    if listed is None:
        return False
    return ships_no_code((path.as_posix(), lambda path=path: dist.locate_file(path).read_text(encoding="utf-8", errors="replace")) for path in listed)


def wheel_ships_no_code(data: bytes) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = [info.filename for info in archive.infolist() if not info.is_dir()]
            return ships_no_code((name, lambda name=name: archive.read(name).decode("utf-8", "replace")) for name in names)
    except (zipfile.BadZipFile, OSError):
        return False


def license_of_py_dist(dist) -> str:
    found = license_from_metadata(dist.metadata, lambda: [license_file_text(dist)])
    return EMPTY if found == UNKNOWN and dist_ships_no_code(dist) else found


def site_packages(root: Path) -> list[Path]:
    return sorted((root / ".venv").glob("lib/python*/site-packages")) + sorted((root / ".venv").glob("Lib/site-packages"))


def installed_py_licenses(root: Path, normalize) -> dict[str, str]:
    """`name@version` of every installed distribution under .venv, with its license."""
    found: dict[str, str] = {}
    for dist in metadata.distributions(path=[str(p) for p in site_packages(root)]):
        name = dist.metadata.get("Name")
        if name:
            found[f"{normalize(name)}@{dist.version}"] = license_of_py_dist(dist)
    return found


# ---- uv: a package that is not installed here is read from its locked wheel or sdist

def uv_artifacts(lock_text: str, normalize) -> dict[str, list[tuple[str, str]]]:
    """`name@version` -> (url, sha256) of its wheels first, then its sdist, as uv.lock records them."""
    found: dict[str, list[tuple[str, str]]] = {}
    for block in re.split(r"^\[\[package\]\]\s*$", lock_text, flags=re.M)[1:]:
        name = re.search(r'^name = "([^"]+)"', block, re.M)
        version = re.search(r'^version = "([^"]+)"', block, re.M)
        if name and version:
            links = re.findall(r'url = "([^"]+)"[^}\n]*?hash = "sha256:([0-9a-f]{64})"', block)
            found[f"{normalize(name.group(1))}@{version.group(1)}"] = sorted(links, key=lambda link: not link[0].endswith(".whl"))
    return found


def fetch_verified(url: str, sha256: str) -> bytes | None:
    """The bytes at url if they hash to sha256, else None. Only https and file urls are fetched."""
    if not url.startswith(FETCH_SCHEMES):
        return None
    try:
        with urllib.request.urlopen(url, timeout=60) as response:
            data = response.read()
    except (OSError, ValueError):
        return None
    return data if hashlib.sha256(data).hexdigest() == sha256 else None


def zip_members(data: bytes) -> dict[str, str]:
    members: dict[str, str] = {}
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            if WANTED_IN_ARCHIVE.search(info.filename) and info.file_size < MAX_MEMBER:
                members[info.filename] = archive.read(info).decode("utf-8", "replace")
    return members


def tar_members(data: bytes) -> dict[str, str]:
    members: dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
        for item in archive.getmembers():
            wanted = item.isfile() and WANTED_IN_ARCHIVE.search(item.name) and item.size < MAX_MEMBER
            handle = archive.extractfile(item) if wanted else None
            if handle:
                members[item.name] = handle.read().decode("utf-8", "replace")
    return members


def small_text_members(data: bytes, url: str) -> dict[str, str]:
    """Name -> text of the metadata and license files in a wheel (zip) or sdist (tar), or {} if it will not open."""
    try:
        return zip_members(data) if url.endswith((".whl", ".zip")) else tar_members(data)
    except (zipfile.BadZipFile, tarfile.TarError, OSError, EOFError):
        return {}


def license_of_archive(data: bytes, url: str) -> str:
    members = small_text_members(data, url)
    named = sorted((n for n in members if re.search(r"(?:^|/)(?:METADATA|PKG-INFO)$", n)), key=len)
    if not named:
        return UNKNOWN
    files = sorted((n for n in members if n != named[0] and not re.search(r"(?:METADATA|PKG-INFO)$", n)), key=len)
    return license_from_metadata(email.message_from_string(members[named[0]]), lambda: [members[n] for n in files])


def license_of_locked_artifacts(links: list[tuple[str, str]]) -> str:
    for url, sha256 in links[:2]:
        data = fetch_verified(url, sha256)
        found = license_of_archive(data, url) if data else UNKNOWN
        if data and found == UNKNOWN and url.endswith(".whl") and wheel_ships_no_code(data):
            found = EMPTY
        if found != UNKNOWN:
            return found
    return UNKNOWN


def uv_licenses(root: Path, check, locked: set[str]) -> dict[str, str]:
    installed = installed_py_licenses(root, check.normalize_py_name)
    result = {key: installed.get(key, UNKNOWN) for key in sorted(locked)}
    unread = [key for key, found in result.items() if found == UNKNOWN]
    if unread:
        artifacts = uv_artifacts((root / "uv.lock").read_text(encoding="utf-8", errors="replace"), check.normalize_py_name)
        for key in unread:
            result[key] = license_of_locked_artifacts(artifacts.get(key, []))
    return result


# ---- yarn and pnpm: package.json of every installed copy

def license_item(item) -> str:
    if isinstance(item, dict):
        item = item.get("type")
    return spdx_from_text(item) if isinstance(item, str) else UNKNOWN


def license_of_package_json(data: dict) -> str:
    value = data.get("license") or data.get("licenses")
    ids = [license_item(item) for item in (value if isinstance(value, list) else [value])]
    return " OR ".join(dict.fromkeys(ids)) if ids and UNKNOWN not in ids else UNKNOWN


def read_text_file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:LICENSE_FILE_START]
    except OSError:
        return ""


def license_files(directory: Path) -> list[Path]:
    try:
        return sorted(p for p in directory.iterdir() if p.is_file() and LICENSE_FILE.match(p.name))
    except OSError:
        return []


def license_of_files(directory: Path) -> str:
    return first_known([lambda f=f: spdx_from_license_text(read_text_file(f)) for f in license_files(directory)])


def js_license(directory: Path, data: dict) -> str:
    found = license_of_package_json(data)
    return found if found != UNKNOWN else license_of_files(directory)


def real_dirs(folder: Path) -> list[Path]:
    try:
        return sorted(p for p in folder.iterdir() if p.is_dir() and not p.is_symlink() and not p.name.startswith("."))
    except OSError:
        return []


def package_dirs(node_modules: Path) -> Iterable[Path]:
    """Every package folder in a node_modules folder, scoped ones and nested node_modules copies included."""
    for entry in real_dirs(node_modules):
        for package in (real_dirs(entry) if entry.name.startswith("@") else [entry]):
            yield package
            yield from package_dirs(package / "node_modules")


def read_package_json(directory: Path) -> dict:
    try:
        data = json.loads((directory / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def js_index(roots: Iterable[Path]) -> dict[str, tuple[Path, dict]]:
    """`name@version` -> (folder, package.json) for every installed copy, by folder name and by the name in package.json."""
    index: dict[str, tuple[Path, dict]] = {}
    for root in roots:
        for directory in package_dirs(root):
            data = read_package_json(directory)
            folder_name = "/".join(directory.parts[-2:]) if directory.parent.name.startswith("@") else directory.name
            for name in {folder_name, data.get("name")}:
                if isinstance(name, str) and isinstance(data.get("version"), str):
                    index.setdefault(f"{name}@{data['version']}", (directory, data))
    return index


def optional_parents(index: dict[str, tuple[Path, dict]]) -> dict[str, str]:
    """`child@version` -> the installed package that pins it exactly in optionalDependencies (esbuild's platform binaries)."""
    parents: dict[str, str] = {}
    for key, (_, data) in index.items():
        pins = data.get("optionalDependencies")
        for child, version in (pins.items() if isinstance(pins, dict) else []):
            parents.setdefault(f"{child}@{version}", key)
    return parents


def registry_license(key: str) -> str:
    """The license in the npm registry's record of exactly this name@version (for a package not installed on this machine)."""
    name, _, version = key.rpartition("@")
    url = f"{os.environ.get('SC_NPM_REGISTRY', NPM_REGISTRY).rstrip('/')}/{name}/{version}"
    if not url.startswith(FETCH_SCHEMES):
        return UNKNOWN
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            data = json.loads(response.read(MAX_JSON))
    except (OSError, ValueError):
        return UNKNOWN
    return license_of_package_json(data) if isinstance(data, dict) and data.get("version") == version else UNKNOWN


def js_licenses(index: dict[str, tuple[Path, dict]], locked: set[str]) -> dict[str, str]:
    parents = optional_parents(index)
    result = {}
    for key in sorted(locked):
        found = js_license(*index[key]) if key in index else UNKNOWN
        if found == UNKNOWN and key in parents:
            found = js_license(*index[parents[key]])
        result[key] = found if found != UNKNOWN else registry_license(key)
    return result


def pnpm_roots(root: Path) -> list[Path]:
    return [store / "node_modules" for store in real_dirs(root / PNPM_STORE)]


# ---- go: the LICENSE file of each module in the module cache

def go_module_cache() -> Path:
    configured = os.environ.get("GOMODCACHE", "")
    if not configured:
        try:
            configured = subprocess.run(["go", "env", "GOMODCACHE"], capture_output=True, text=True, timeout=30).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            configured = ""
    return Path(configured) if configured else Path.home() / "go" / "pkg" / "mod"


def go_escape(module: str) -> str:
    """Go writes a capital letter in a module path as `!` and the lower-case letter on disk."""
    return re.sub(r"[A-Z]", lambda m: "!" + m.group().lower(), module)


def go_sum_hashes(text: str) -> dict[str, str]:
    """`module@version` -> its `h1:` source hash, from the go.sum lines that are not `/go.mod` lines."""
    parts = (line.split() for line in text.splitlines())
    return {f"{p[0]}@{p[1]}": p[2] for p in parts if len(p) == 3 and not p[1].endswith("/go.mod")}


def dirhash1(archive: zipfile.ZipFile) -> str:
    """Go's `h1:` hash of a module zip: sha256 over the sorted `sha256-of-file  name` lines."""
    names = sorted(info.filename for info in archive.infolist() if not info.is_dir())
    lines = "".join(f"{hashlib.sha256(archive.read(name)).hexdigest()}  {name}\n" for name in names)
    return "h1:" + base64.b64encode(hashlib.sha256(lines.encode()).digest()).decode()


def license_of_module_zip(data: bytes, prefix: str, expected_hash: str) -> str:
    """The license of a module zip that hashes to the go.sum `h1:` value, read from the LICENSE files at its root."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if dirhash1(archive) != expected_hash:
                return UNKNOWN
            roots = [i for i in archive.infolist() if i.filename.startswith(prefix) and "/" not in i.filename[len(prefix):]]
            texts = [archive.read(i).decode("utf-8", "replace") for i in roots if LICENSE_FILE.match(i.filename[len(prefix):])]
    except (zipfile.BadZipFile, OSError):
        return UNKNOWN
    return first_known([lambda t=t: spdx_from_license_text(t[:LICENSE_FILE_START]) for t in texts])


def go_proxy_license(key: str, expected_hash: str) -> str:
    """Read a module that is not in the cache from the Go proxy; the zip must match the h1 hash in go.sum."""
    module, _, version = key.rpartition("@")
    url = f"{os.environ.get('SC_GO_PROXY', GO_PROXY).rstrip('/')}/{go_escape(module)}/@v/{go_escape(version)}.zip"
    if not url.startswith(FETCH_SCHEMES):
        return UNKNOWN
    try:
        with urllib.request.urlopen(url, timeout=120) as response:
            data = response.read(MAX_ZIP)
    except (OSError, ValueError):
        return UNKNOWN
    return license_of_module_zip(data, f"{module}@{version}/", expected_hash)


def go_licenses(root: Path, locked: set[str]) -> dict[str, str]:
    cache, hashes = go_module_cache(), go_sum_hashes((root / "go.sum").read_text(encoding="utf-8", errors="replace"))
    result = {}
    for key in sorted(locked):
        module, _, version = key.rpartition("@")
        found = license_of_files(cache / f"{go_escape(module)}@{version}")
        result[key] = found if found != UNKNOWN else go_proxy_license(key, hashes.get(key, ""))
    return result


def npm_unlicensed(text: str) -> set[str]:
    """`name@version` of each package of a package-lock.json that carries no license field (the others are read from the lockfile itself)."""
    try:
        packages = json.loads(text).get("packages") or {}
    except ValueError:
        return set()
    found = set()
    for path, meta in packages.items():
        has_license = isinstance(meta.get("license"), (str, dict)) and meta.get("license")
        if path and not meta.get("link") and not has_license and isinstance(meta.get("version"), str):
            found.add(f"{path.rsplit('node_modules/', 1)[-1]}@{meta['version']}")
    return found


def locked_for(kind: str, root: Path, check) -> set[str]:
    text = (root / LOCKS[kind]).read_text(encoding="utf-8", errors="replace")
    return npm_unlicensed(text) if kind == "npm" else check.LOCK_READERS[LOCKS[kind]](text)


def licenses_for(kind: str, root: Path, check, locked: set[str]) -> dict[str, str]:
    if kind == "uv":
        return uv_licenses(root, check, locked)
    if kind in ("yarn", "npm"):
        return js_licenses(js_index([root / "node_modules"]), locked)
    if kind == "pnpm":
        return js_licenses(js_index(pnpm_roots(root)), locked)
    return go_licenses(root, locked)


SETUP_HINTS = {"uv": ("no .venv", ".venv", "uv sync --all-groups --frozen"), "yarn": ("no node_modules", "node_modules", "yarn install --immutable"),
               "npm": ("no node_modules", "node_modules", "npm ci"),
               "pnpm": (f"no {PNPM_STORE}", PNPM_STORE, "pnpm install --frozen-lockfile")}


def not_set_up(kind: str, root: Path) -> str | None:
    if not (root / LOCKS[kind]).is_file():
        return f"no {LOCKS[kind]} in {root}"
    missing, folder, command = SETUP_HINTS.get(kind, ("", "", ""))
    if folder and not (root / folder).is_dir():
        return f"{missing} in {root}: run `{command}` first"
    if kind == "uv" and not site_packages(root):
        return f"no site-packages in {root}/.venv: run `{command}` first"
    return None


def manifest_document(kind: str, root: Path, check, packages: dict[str, str]) -> dict:
    dev = sorted(load_sibling("supply_chain_scope", "supply-chain-scope.py").dev_only(root / LOCKS[kind]) & set(packages))
    empty = sorted(key for key, lic in packages.items() if lic == EMPTY)
    return {"schema": 2, "lockfile": LOCKS[kind], "generated_by": "supply-chain-licenses.py", "packages": packages, "dev": dev, "empty": empty,
            "distribution": check.read_distribution(root)[0]}


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in LOCKS or len(argv) > 2:
        sys.stderr.write(f"usage: supply-chain-licenses.py {'|'.join(LOCKS)} [ROOT]\n")
        return 2
    kind, root = argv[0], Path(argv[1] if len(argv) > 1 else ".").resolve()
    problem = not_set_up(kind, root)
    if problem:
        sys.stderr.write(f"supply-chain-licenses: {problem}\n")
        return 2
    check = load_check_module()
    locked = locked_for(kind, root, check)
    packages = licenses_for(kind, root, check, locked)
    unknown = [key for key, lic in packages.items() if lic == UNKNOWN]
    document = manifest_document(kind, root, check, packages)
    (root / check.MANIFEST_FILE).write_text(json.dumps(document, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    sys.stdout.write(f"wrote {check.MANIFEST_FILE}: {len(packages)} packages ({len(document['dev'])} dev-only), {len(unknown)} unknown\n")
    if unknown:
        sys.stderr.write(f"supply-chain-licenses: license not readable for {', '.join(unknown)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
