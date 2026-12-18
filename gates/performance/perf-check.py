"""Static AST checker for slow Python patterns."""

import argparse
import ast
import fnmatch
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path

SKIP_DIRS: frozenset[str] = frozenset({"tests", "node_modules", ".venv", "vendor"})
HTTP_METHODS: frozenset[str] = frozenset(
    {"get", "post", "put", "patch", "delete", "head", "request"}
)
HTTPX_TARGETS: frozenset[str] = HTTP_METHODS | frozenset({"Client", "AsyncClient"})
SUBPROC_CALLS: frozenset[str] = frozenset(
    {"subprocess.run", "subprocess.call", "subprocess.check_output"}
)
KNOWN_RULES: frozenset[str] = frozenset(
    {
        "perf-http-timeout",
        "perf-query-in-loop",
        "perf-row-loop",
        "perf-unbounded-cache",
        "perf-blocking-in-async",
        "perf-sleep-poll",
        "perf-parse",
    }
)
SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
LOOP_NODES = (ast.For, ast.AsyncFor, ast.While)
COMP_NODES = (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)
CTX_NODES = (*SCOPE_NODES, *LOOP_NODES, *COMP_NODES, ast.comprehension)


@dataclass(frozen=True)
class Ctx:
    """Lexical context propagated down the AST during a single ast.walk."""

    in_query_loop: bool = False
    in_for_iter: bool = False
    in_async: bool = False
    in_while_true: bool = False


ROOT_CTX = Ctx()
ASYNC_CTX = Ctx(in_async=True)


@dataclass(frozen=True)
class Finding:
    """A single performance, parse, or waiver finding."""

    rule_id: str
    path: str
    line: int
    what: str
    hint: str

    def format_line(self) -> str:
        """Format the finding as '<rule-id> <path>:<line> <what>; fix: <hint>'."""
        return f"{self.rule_id} {self.path}:{self.line} {self.what}; fix: {self.hint}"


@dataclass(frozen=True)
class Waiver:
    """A parsed entry from .performance-allow."""

    rule_id: str
    pattern: str
    line: int


def _set_ctx(nodes: Iterable[ast.AST], ctx: Ctx, ctx_map: dict[int, Ctx]) -> None:
    if ctx is ROOT_CTX:
        return
    for child in nodes:
        ctx_map[id(child)] = ctx


def _propagate_scope(node: ast.AST, ctx: Ctx, ctx_map: dict[int, Ctx]) -> None:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        type_params: tuple[ast.AST, ...] = tuple(getattr(node, "type_params", ()))
        outer: list[ast.AST] = [*node.decorator_list, node.args, *type_params]
        if node.returns is not None:
            outer.append(node.returns)
        _set_ctx(outer, ctx, ctx_map)
        if isinstance(node, ast.AsyncFunctionDef):
            _set_ctx(node.body, ASYNC_CTX, ctx_map)
        return
    if isinstance(node, ast.Lambda):
        _set_ctx((node.args,), ctx, ctx_map)
        return
    if isinstance(node, ast.ClassDef):
        type_params = tuple(getattr(node, "type_params", ()))
        outer_cls: list[ast.AST] = [
            *node.bases,
            *node.keywords,
            *node.decorator_list,
            *type_params,
        ]
        _set_ctx(outer_cls, ctx, ctx_map)


def _propagate_loop(node: ast.AST, ctx: Ctx, ctx_map: dict[int, Ctx]) -> None:
    base = replace(ctx, in_for_iter=False)
    if isinstance(node, (ast.For, ast.AsyncFor)):
        is_lit = isinstance(node.iter, (ast.Tuple, ast.List))
        _set_ctx([node.target, *node.orelse], base, ctx_map)
        _set_ctx((node.iter,), replace(base, in_for_iter=True), ctx_map)
        loop_flag = True if not is_lit else base.in_query_loop
        _set_ctx(node.body, replace(base, in_query_loop=loop_flag), ctx_map)
        return
    if isinstance(node, ast.While):
        is_true = isinstance(node.test, ast.Constant) and node.test.value is True
        _set_ctx([node.test, *node.orelse], base, ctx_map)
        poll_flag = True if is_true else base.in_while_true
        body_ctx = replace(base, in_query_loop=True, in_while_true=poll_flag)
        _set_ctx(node.body, body_ctx, ctx_map)


def _propagate_comp(node: ast.AST, ctx: Ctx, ctx_map: dict[int, Ctx]) -> None:
    if isinstance(node, ast.comprehension):
        is_lit = isinstance(node.iter, (ast.Tuple, ast.List))
        base = replace(ctx, in_for_iter=False)
        _set_ctx((node.target,), base, ctx_map)
        _set_ctx((node.iter,), replace(base, in_for_iter=True), ctx_map)
        loop_flag = True if not is_lit else base.in_query_loop
        _set_ctx(node.ifs, replace(base, in_query_loop=loop_flag), ctx_map)
        return
    if isinstance(node, COMP_NODES):
        loop_on = ctx.in_query_loop
        for gen in node.generators:
            gen_ctx = replace(ctx, in_query_loop=loop_on, in_for_iter=False)
            _set_ctx((gen,), gen_ctx, ctx_map)
            if not isinstance(gen.iter, (ast.Tuple, ast.List)):
                loop_on = True
        elts = [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
        _set_ctx(elts, replace(ctx, in_query_loop=loop_on, in_for_iter=False), ctx_map)


def _propagate_ctx(node: ast.AST, ctx: Ctx, ctx_map: dict[int, Ctx]) -> None:
    if isinstance(node, SCOPE_NODES):
        _propagate_scope(node, ctx, ctx_map)
    elif isinstance(node, LOOP_NODES):
        _propagate_loop(node, ctx, ctx_map)
    elif isinstance(node, (*COMP_NODES, ast.comprehension)):
        _propagate_comp(node, ctx, ctx_map)
    else:
        _set_ctx(ast.iter_child_nodes(node), ctx, ctx_map)


def _plain_import_names(node: ast.Import) -> dict[str, str]:
    """`import a.b` binds `a`; `import a.b as c` binds `c` to the whole path."""
    return {i.asname or i.name.split(".", 1)[0]: i.name if i.asname else i.name.split(".", 1)[0] for i in node.names}


def _from_import_names(node: ast.ImportFrom) -> dict[str, str]:
    if node.level or node.module is None:
        return {}
    return {i.asname or i.name: f"{node.module}.{i.name}" for i in node.names if i.name != "*"}


def _record_import(node: ast.Import | ast.ImportFrom, aliases: dict[str, str]) -> None:
    names = _plain_import_names(node) if isinstance(node, ast.Import) else _from_import_names(node)
    aliases.update(names)


def _resolve_expr(expr: ast.AST, aliases: dict[str, str]) -> str | None:
    parts: list[str] = []
    cur = expr
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if not isinstance(cur, ast.Name) or cur.id not in aliases:
        return None
    base = aliases[cur.id]
    if not parts:
        return base
    parts.reverse()
    return f"{base}.{'.'.join(parts)}"


def _is_none_const(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _find_kw(call: ast.Call, name: str) -> ast.AST | None:
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def _has_kw_unpack(call: ast.Call) -> bool:
    return any(kw.arg is None for kw in call.keywords)


def _starts_with_select(arg: ast.AST) -> bool:
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value.lstrip().upper().startswith("SELECT")
    if isinstance(arg, ast.JoinedStr) and arg.values:
        first = arg.values[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            return first.value.lstrip().upper().startswith("SELECT")
    return False


def _needs_requests_timeout(call: ast.Call) -> bool:
    kw = _find_kw(call, "timeout")
    return kw is None or _is_none_const(kw)


def _needs_urlopen_timeout(call: ast.Call) -> bool:
    val = call.args[2] if len(call.args) >= 3 else _find_kw(call, "timeout")
    return val is None or _is_none_const(val)


def _check_http_timeout(
    call: ast.Call, target: str | None, rel_path: str
) -> Finding | None:
    if target is None or _has_kw_unpack(call):
        return None
    bad = False
    if target.startswith("requests.") and target[9:] in HTTP_METHODS:
        bad = _needs_requests_timeout(call)
    elif target.startswith("httpx.") and target[6:] in HTTPX_TARGETS:
        bad = _is_none_const(_find_kw(call, "timeout"))
    elif target == "urllib.request.urlopen":
        bad = _needs_urlopen_timeout(call)
    if not bad:
        return None
    return Finding(
        "perf-http-timeout",
        rel_path,
        call.lineno,
        f"{target} call missing finite timeout",
        "pass a numeric timeout argument",
    )


def _check_query_in_loop(call: ast.Call, ctx: Ctx, rel_path: str) -> Finding | None:
    if not ctx.in_query_loop or not call.args:
        return None
    func = call.func
    if not isinstance(func, ast.Attribute):
        return None
    if func.attr not in ("execute", "fetchone"):
        return None
    if not _starts_with_select(call.args[0]):
        return None
    return Finding(
        "perf-query-in-loop",
        rel_path,
        call.lineno,
        f"SELECT query via .{func.attr}() inside loop",
        "batch queries outside the loop",
    )


def _check_row_loop(call: ast.Call, ctx: Ctx, rel_path: str) -> Finding | None:
    if not ctx.in_for_iter:
        return None
    if isinstance(call.func, ast.Attribute) and call.func.attr == "iterrows":
        return Finding(
            "perf-row-loop",
            rel_path,
            call.lineno,
            "DataFrame.iterrows() inside for loop",
            "use vectorized operations or .itertuples()",
        )
    return None


def _has_parameters(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    args = fn.args
    if args.posonlyargs or args.args or args.kwonlyargs:
        return True
    return args.vararg is not None or args.kwarg is not None


def _is_unbounded_dec(dec: ast.AST, aliases: dict[str, str]) -> bool:
    if isinstance(dec, (ast.Name, ast.Attribute)):
        return _resolve_expr(dec, aliases) == "functools.cache"
    if not isinstance(dec, ast.Call):
        return False
    target = _resolve_expr(dec.func, aliases)
    if target == "functools.cache":
        return True
    if target != "functools.lru_cache":
        return False
    if dec.args and _is_none_const(dec.args[0]):
        return True
    return _is_none_const(_find_kw(dec, "maxsize"))


def _check_func_cache(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    aliases: dict[str, str],
    rel_path: str,
) -> list[Finding]:
    if not fn.decorator_list or not _has_parameters(fn):
        return []
    out: list[Finding] = []
    for dec in fn.decorator_list:
        if _is_unbounded_dec(dec, aliases):
            out.append(
                Finding(
                    "perf-unbounded-cache",
                    rel_path,
                    dec.lineno,
                    f"unbounded cache decorator on '{fn.name}'",
                    "use functools.lru_cache(maxsize=128)",
                )
            )
    return out


def _is_blocking_target(target: str) -> bool:
    if target in SUBPROC_CALLS or target.startswith("requests."):
        return True
    return target in ("time.sleep", "urllib.request.urlopen")


def _check_blocking_async(
    call: ast.Call, ctx: Ctx, target: str | None, rel_path: str
) -> Finding | None:
    if not ctx.in_async or target is None or not _is_blocking_target(target):
        return None
    return Finding(
        "perf-blocking-in-async",
        rel_path,
        call.lineno,
        f"blocking call {target} inside async def",
        "use an async client or asyncio.to_thread()",
    )


def _check_sleep_poll(
    call: ast.Call, ctx: Ctx, target: str | None, rel_path: str
) -> Finding | None:
    if not ctx.in_while_true or target != "time.sleep" or not call.args:
        return None
    arg = call.args[0]
    if isinstance(arg, ast.Constant) and type(arg.value) in (int, float):
        if float(arg.value) < 0.1:
            return Finding(
                "perf-sleep-poll",
                rel_path,
                call.lineno,
                "tight time.sleep(<0.1) polling inside while True",
                "use an event/condition or sleep >= 0.1s",
            )
    return None


def _evaluate_call(
    call: ast.Call, ctx: Ctx, aliases: dict[str, str], rel_path: str
) -> list[Finding]:
    target = _resolve_expr(call.func, aliases)
    candidates = (
        _check_http_timeout(call, target, rel_path),
        _check_query_in_loop(call, ctx, rel_path),
        _check_row_loop(call, ctx, rel_path),
        _check_blocking_async(call, ctx, target, rel_path),
        _check_sleep_poll(call, ctx, target, rel_path),
    )
    return [item for item in candidates if item is not None]


def _collect_findings(
    funcs: list[ast.FunctionDef | ast.AsyncFunctionDef],
    calls: list[tuple[ast.Call, Ctx]],
    aliases: dict[str, str],
    rel_path: str,
) -> list[Finding]:
    findings: list[Finding] = []
    for fn in funcs:
        findings.extend(_check_func_cache(fn, aliases, rel_path))
    for call, ctx in calls:
        findings.extend(_evaluate_call(call, ctx, aliases, rel_path))
    return findings


def _parse_error_finding(exc: SyntaxError | ValueError, rel_path: str) -> Finding:
    line = exc.lineno if isinstance(exc, SyntaxError) and exc.lineno else 1
    return Finding(
        "perf-parse",
        rel_path,
        line,
        "file failed to parse",
        "fix Python syntax error",
    )


def check_source(source: bytes | str, rel_path: str) -> list[Finding]:
    """Parse Python source and inspect it with one ast.walk traversal."""
    try:
        tree = ast.parse(source, filename=rel_path)
    except (SyntaxError, ValueError) as exc:
        return [_parse_error_finding(exc, rel_path)]
    aliases: dict[str, str] = {}
    calls: list[tuple[ast.Call, Ctx]] = []
    funcs: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    ctx_map: dict[int, Ctx] = {}
    for node in ast.walk(tree):
        ctx = ctx_map.pop(id(node), ROOT_CTX)
        if ctx is not ROOT_CTX or isinstance(node, CTX_NODES):
            _propagate_ctx(node, ctx, ctx_map)
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            _record_import(node, aliases)
        elif isinstance(node, ast.Call):
            calls.append((node, ctx))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs.append(node)
    return _collect_findings(funcs, calls, aliases, rel_path)


def _should_skip(rel_path: str) -> bool:
    parts = rel_path.split("/")
    name = parts[-1]
    if name == "conftest.py" or name.startswith("test_"):
        return True
    return any(part in SKIP_DIRS for part in parts[:-1])


def list_repo_files(root: Path) -> list[str] | None:
    """List tracked Python files via git ls-files, or None if not a git repo."""
    if not root.is_dir():
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--", "*.py"],
            capture_output=True,
            check=False,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    raw = proc.stdout.decode("utf-8", errors="replace")
    paths = [p for p in raw.split("\x00") if p and not _should_skip(p)]
    paths.sort()
    return paths


def _parse_waiver_line(stripped: str, line_no: int) -> Waiver | Finding:
    if "#" not in stripped:
        return Finding(
            "perf-invalid-waiver",
            ".performance-allow",
            line_no,
            "waiver missing '# <reason>'",
            "format as '<rule-id> <path-glob> # <reason>'",
        )
    head, reason = stripped.split("#", 1)
    parts = head.split()
    if not reason.strip() or len(parts) != 2:
        return Finding(
            "perf-invalid-waiver",
            ".performance-allow",
            line_no,
            "invalid waiver syntax or empty reason",
            "format as '<rule-id> <path-glob> # <reason>'",
        )
    rule_id, pattern = parts[0], parts[1]
    if rule_id not in KNOWN_RULES:
        return Finding(
            "perf-invalid-waiver",
            ".performance-allow",
            line_no,
            f"unknown rule id '{rule_id}'",
            "use a valid perf-* rule id",
        )
    return Waiver(rule_id, pattern, line_no)


def load_waivers(root: Path) -> tuple[list[Waiver], list[Finding]]:
    """Load waivers and waiver format errors from ROOT/.performance-allow."""
    allow_path = root / ".performance-allow"
    if not allow_path.is_file():
        return [], []
    try:
        content = allow_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [], []
    waivers: list[Waiver] = []
    errors: list[Finding] = []
    for idx, line in enumerate(content.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parsed = _parse_waiver_line(stripped, idx)
        if isinstance(parsed, Waiver):
            waivers.append(parsed)
        else:
            errors.append(parsed)
    return waivers, errors


def _glob_matches(path: str, pattern: str) -> bool:
    norm = pattern[2:] if pattern.startswith("./") else pattern
    if fnmatch.fnmatchcase(path, norm):
        return True
    if "**/" in norm:
        return fnmatch.fnmatchcase(path, norm.replace("**/", ""))
    return False


def apply_waivers(findings: list[Finding], waivers: list[Waiver]) -> list[Finding]:
    """Filter waived findings and report any stale waivers."""
    kept: list[Finding] = []
    used: set[int] = set()
    for finding in findings:
        matched = False
        for idx, waiver in enumerate(waivers):
            if finding.rule_id == waiver.rule_id and _glob_matches(
                finding.path, waiver.pattern
            ):
                used.add(idx)
                matched = True
        if not matched:
            kept.append(finding)
    for idx, waiver in enumerate(waivers):
        if idx not in used:
            kept.append(
                Finding(
                    "perf-stale-waiver",
                    ".performance-allow",
                    waiver.line,
                    f"waiver '{waiver.rule_id} {waiver.pattern}' matched nothing",
                    "remove unused waiver from .performance-allow",
                )
            )
    return kept


def _read_and_check(full_path: Path, rel_path: str) -> list[Finding]:
    try:
        raw = full_path.read_bytes()
    except OSError:
        return []
    return check_source(raw, rel_path)


def run_repo(root: Path) -> tuple[int, list[Finding]]:
    """Check all tracked Python files in root and return (exit_code, findings)."""
    rel_paths = list_repo_files(root)
    if rel_paths is None:
        return 2, []
    waivers, waiver_errors = load_waivers(root)
    code_findings: list[Finding] = []
    for rel_path in rel_paths:
        full_path = root / rel_path
        if full_path.is_file():
            code_findings.extend(_read_and_check(full_path, rel_path))
    final = apply_waivers(code_findings, waivers)
    final.extend(waiver_errors)
    final.sort(key=lambda item: (item.path, item.line, item.rule_id))
    return (1 if final else 0), final


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for perf-check.py."""
    parser = argparse.ArgumentParser(description="Find slow patterns in Python code.")
    parser.add_argument("root", nargs="?", default=".", help="Git repository root.")
    ns = parser.parse_args(argv)
    code, findings = run_repo(Path(ns.root))
    for item in findings:
        sys.stdout.write(f"{item.format_line()}\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
