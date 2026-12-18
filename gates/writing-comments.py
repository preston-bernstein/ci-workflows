#!/usr/bin/env python3
"""Reduce a source file to its prose, so Vale lints comments and docstrings and nothing else. Pack: writing.

    writing-comments.py SOURCE DEST

DEST gets one line for each line of SOURCE (so a finding keeps its real line number). A comment or docstring line
becomes a plain comment line in the language's own syntax; everything else (code, strings, identifiers) is blank.
A `backtick span` inside a comment is a code name, not prose, so it is blanked too (Vale does the same in Markdown).

Without a Vale grammar, Vale reads quote marks as comment delimiters and flags names inside strings; this removes them.
Python is read with tokenize and ast; the other languages with one regex that tells a string from a comment.
Standard library only. Exit 2 for a file type it does not know.
"""
import ast
import io
import re
import sys
import tokenize
from pathlib import Path

SLASH_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"|`(?:\\.|[^`\\])*`|'(?:\\.|[^'\\\n])*'", re.S)
# In Go, Java, C, Rust and Swift a quote is a one-character literal (or a lifetime), never a string that runs on.
SLASH_COMMENT_CHARS = re.compile(r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"|`(?:\\.|[^`\\])*`|'(?:\\.|[^'\\\n]){1,2}'", re.S)
HASH_COMMENT = re.compile(r"#[^\n]*|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'")
STRING_QUOTES_JS = {".js", ".jsx", ".ts", ".tsx", ".css"}
SLASH_EXT = {".js", ".jsx", ".ts", ".tsx", ".go", ".java", ".rs", ".c", ".h", ".cc", ".cpp", ".swift", ".css"}
CODE_SPAN = re.compile(r"`[^`\n]*`")


def prose_line(text: str) -> str:
    return CODE_SPAN.sub(lambda m: " " * len(m.group()), text).rstrip()


def render(prose: dict[int, str], count: int, ext: str) -> str:
    """One output line per source line; `prose` maps a 1-based line number to its comment text."""
    wrap = {".css": "/* %s */", ".rb": "# %s", ".py": "# %s"}.get(ext, "// %s")
    lines = []
    for n in range(1, count + 1):
        text = prose_line(prose.get(n, ""))
        lines.append(wrap % text if text.strip() else "")
    return "\n".join(lines) + "\n"


def python_prose(source: str) -> dict[int, str]:
    prose: dict[int, str] = {}
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type == tokenize.COMMENT:
            prose[tok.start[0]] = tok.string.lstrip("#").strip()
    lines = source.splitlines()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and ast.get_docstring(node, clean=False):
            doc = node.body[0]
            for n in range(doc.lineno, doc.end_lineno + 1):
                prose[n] = re.sub(r"^\s*[rRuU]*(\"\"\"|'''|\"|')|(\"\"\"|'''|\"|')\s*$", "", lines[n - 1]).strip()
    return prose


def regex_prose(source: str, pattern: re.Pattern) -> dict[int, str]:
    prose: dict[int, str] = {}
    for m in pattern.finditer(source):
        body = m.group()
        if not body.startswith(("//", "/*", "#")):
            continue
        first = source.count("\n", 0, m.start()) + 1
        body = body[2:-2] if body.startswith("/*") else body.lstrip("/#")
        for offset, text in enumerate(body.split("\n")):
            prose[first + offset] = text.strip().lstrip("*").strip()
    return prose


def view(source: str, ext: str) -> str:
    count = len(source.splitlines())
    if ext == ".py":
        return render(python_prose(source), count, ext)
    if ext == ".rb":
        return render(regex_prose(source, HASH_COMMENT), count, ext)
    pattern = SLASH_COMMENT if ext in STRING_QUOTES_JS else SLASH_COMMENT_CHARS
    return render(regex_prose(source, pattern), count, ext)


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    src, dest = Path(argv[1]), Path(argv[2])
    if src.suffix != ".py" and src.suffix != ".rb" and src.suffix not in SLASH_EXT:
        print(f"writing-comments: no comment syntax known for {src.suffix}", file=sys.stderr)
        return 2
    dest.write_text(view(src.read_text(errors="ignore"), src.suffix))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
