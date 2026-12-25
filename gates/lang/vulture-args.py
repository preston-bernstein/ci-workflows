#!/usr/bin/env python3
"""Print the vulture options the python-uv gate passes. Pack: python-uv, rule py-dead-code.

    python3 -I vulture-args.py [ROOT]

vulture takes a command-line option over the same key in pyproject.toml, so an option on the command line replaces the
repo's list instead of adding to it. This merges the pack defaults below with the repo's own `[tool.vulture]`
`ignore_decorators` and `ignore_names`, then prints two options, one word per line: `--ignore-decorators`, the
comma-joined list, `--ignore-names`, the list. A repo can add to the defaults; it cannot remove one.

Every default is code that a framework or the standard library calls by name or through a decorator, so no
call site exists for vulture to see. A name that only looks like one of these in your own code (a function called
`format` that nothing calls) is hidden too: that is the price of a name list, so each name here is a stdlib hook name.
Exit 0, or 2 when pyproject.toml cannot be read. Before Python 3.11 (no tomllib) it reads the two lists with a regex.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

# Route, event and validator decorators. FastAPI and Starlette register the function; nothing else calls it.
DECORATORS = (
    "@app.*", "@router.*",                                           # FastAPI/Starlette: @app.get, @router.post, @app.on_event, @app.exception_handler
    "@field_validator", "@model_validator", "@field_serializer", "@computed_field",   # pydantic, whose models FastAPI reads
    "@atexit.register", "@*.register",                               # atexit and functools.singledispatch hooks
)
# Methods a stdlib base class calls by name.
NAMES = (
    "format", "formatTime", "formatException", "formatStack", "emit",                   # logging.Formatter, logging.Handler
    "handle_starttag", "handle_endtag", "handle_startendtag", "handle_data", "handle_comment",   # html.parser.HTMLParser
    "handle_entityref", "handle_charref", "handle_decl", "handle_pi",
    "do_GET", "do_POST", "do_PUT", "do_PATCH", "do_DELETE", "do_HEAD", "do_OPTIONS", "log_message",   # http.server.BaseHTTPRequestHandler
    "setUp", "tearDown", "setUpClass", "tearDownClass",              # unittest.TestCase
    "row_factory",                                                   # sqlite3.Connection attribute that sqlite3 reads
    "model_config",                                                  # pydantic model option
)


def parse_toml(text: str) -> dict | None:
    """The parsed file, or None on Python before 3.11 (no tomllib, such as the system python on a Mac)."""
    try:
        import tomllib
    except ModuleNotFoundError:
        return None
    return tomllib.loads(text)


def listed_without_tomllib(text: str, key: str) -> list[str]:
    section = re.search(r"^\[tool\.vulture\]\s*$(.*?)(?=^\[|\Z)", text, re.M | re.S)
    body = re.search(rf"^{key}\s*=\s*\[(.*?)\]", section.group(1), re.M | re.S) if section else None
    return [a or b for a, b in re.findall(r"\"([^\"]*)\"|'([^']*)'", body.group(1))] if body else []


def own(root: Path, key: str) -> list[str]:
    """The repo's `[tool.vulture]` list for `key`, or nothing."""
    path = root / "pyproject.toml"
    try:
        text = path.read_text(encoding="utf-8")
        parsed = parse_toml(text)
        if parsed is None:
            return listed_without_tomllib(text, key)
        value = parsed.get("tool", {}).get("vulture", {}).get(key, [])
    except (OSError, ValueError) as error:  # tomllib.TOMLDecodeError is a ValueError
        raise SystemExit(f"vulture-args: cannot read {path}: {error}") from error
    return [value] if isinstance(value, str) else [str(v) for v in value]


def merged(defaults: tuple[str, ...], extra: list[str]) -> list[str]:
    return list(dict.fromkeys([*defaults, *extra]))


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else ".")
    sys.stdout.write("--ignore-decorators\n" + ",".join(merged(DECORATORS, own(root, "ignore_decorators"))) + "\n")
    sys.stdout.write("--ignore-names\n" + ",".join(merged(NAMES, own(root, "ignore_names"))) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
