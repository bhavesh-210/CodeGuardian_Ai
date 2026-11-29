"""Feature 3 - Code inspector (AST).

Builds a symbol map of the project and picks only the code that matters for
a failure: the functions in the traceback, the functions they call (one hop),
the failing test, and the functions holding the most suspicious lines.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path

from .test_runner import Failure

MAX_SNIPPET_LINES = 80


@dataclass
class Symbol:
    name: str            # qualified, e.g. "Cart.total"
    file: str            # path relative to repo
    start: int
    end: int
    calls: set[str] = field(default_factory=set)


def is_test_file(rel: str) -> bool:
    p = Path(rel)
    return (
        p.name.startswith("test_") or p.name.endswith("_test.py") or p.name == "conftest.py"
        or "tests" in p.parts or "test" in p.parts
    )


def python_files(repo: Path) -> list[Path]:
    skip = {".git", ".venv", "venv", "__pycache__", ".codeguardian", "node_modules"}
    return [p for p in repo.rglob("*.py") if not (set(p.relative_to(repo).parts) & skip)]


class _Visitor(ast.NodeVisitor):
    def __init__(self, rel: str):
        self.rel = rel
        self.stack: list[str] = []
        self.symbols: list[Symbol] = []

    def _func(self, node):
        qual = ".".join(self.stack + [node.name])
        calls = set()
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call):
                f = sub.func
                if isinstance(f, ast.Name):
                    calls.add(f.id)
                elif isinstance(f, ast.Attribute):
                    calls.add(f.attr)
        start = min([node.lineno] + [d.lineno for d in node.decorator_list])
        self.symbols.append(Symbol(qual, self.rel, start, node.end_lineno or node.lineno, calls))
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = _func
    visit_AsyncFunctionDef = _func

    def visit_ClassDef(self, node):
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()


def build_symbol_map(repo: Path) -> list[Symbol]:
    symbols: list[Symbol] = []
    for path in python_files(repo):
        rel = str(path.relative_to(repo))
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        v = _Visitor(rel)
        v.visit(tree)
        symbols.extend(v.symbols)
    return symbols


def enclosing_symbol(symbols: list[Symbol], rel: str, line: int) -> Symbol | None:
    best = None
    for s in symbols:
        if s.file == rel and s.start <= line <= s.end:
            if best is None or (s.end - s.start) < (best.end - best.start):
                best = s
    return best


def _rel(repo: Path, path: str) -> str | None:
    p = Path(path)
    if p.is_absolute():
        try:
            return str(p.resolve().relative_to(repo.resolve()))
        except ValueError:
            return None
    return str(p) if (repo / p).exists() else None


def _snippet(repo: Path, sym: Symbol, reason: str) -> dict:
    lines = (repo / sym.file).read_text(encoding="utf-8", errors="replace").splitlines()
    end = min(sym.end, sym.start + MAX_SNIPPET_LINES - 1)
    body = "\n".join(f"{i:4d} | {lines[i - 1]}" for i in range(sym.start, end + 1))
    return {"file": sym.file, "symbol": sym.name, "start": sym.start, "end": sym.end, "reason": reason, "code": body}


def select_context(repo: Path, failures: list[Failure], suspicious: list[dict] | None = None,
                   max_snippets: int = 8) -> list[dict]:
    """Pick the code snippets to show the LLM, most relevant first."""
    symbols = build_symbol_map(repo)
    by_name: dict[str, list[Symbol]] = {}
    for s in symbols:
        by_name.setdefault(s.name.split(".")[-1], []).append(s)

    chosen: list[tuple[Symbol, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(sym: Symbol | None, reason: str):
        if sym and (sym.file, sym.name) not in seen and len(chosen) < max_snippets:
            seen.add((sym.file, sym.name))
            chosen.append((sym, reason))

    # 1. suspicious lines from fault localization (source code only)
    for s in suspicious or []:
        add(enclosing_symbol(symbols, s["file"], s["line"]), f"suspicious line {s['line']} (score {s['score']})")

    # 2. traceback frames: source functions first, then the failing test
    for f in failures:
        for fr in reversed(f.frames):
            rel = _rel(repo, fr.path)
            if rel and not is_test_file(rel):
                add(enclosing_symbol(symbols, rel, fr.lineno), f"in traceback of {f.nodeid}")
        # 3. one hop in the call graph from the failing test
        test_file, _, test_name = f.nodeid.partition("::")
        test_name = test_name.split("[")[0].split("::")[-1]
        test_sym = next((s for s in symbols if s.file == test_file and s.name.split(".")[-1] == test_name), None)
        if test_sym:
            for callee in sorted(test_sym.calls):
                for cand in by_name.get(callee, []):
                    if not is_test_file(cand.file):
                        add(cand, f"called by {test_name}")

    # failing tests themselves go last, they are context, not things to edit
    for f in failures:
        test_file, _, test_name = f.nodeid.partition("::")
        test_name = test_name.split("[")[0].split("::")[-1]
        test_sym = next((s for s in symbols if s.file == test_file and s.name.split(".")[-1] == test_name), None)
        if test_sym and (test_sym.file, test_sym.name) not in seen:
            seen.add((test_sym.file, test_sym.name))
            chosen.append((test_sym, "failing test (read-only)"))

    return [_snippet(repo, s, r) for s, r in chosen]


def function_source(path: Path, func_name: str) -> str | None:
    """Return the source of a top-level or nested function by (qualified) name."""
    try:
        tree = ast.parse(path.read_text())
    except (SyntaxError, FileNotFoundError):
        return None
    v = _Visitor(path.name)
    v.visit(tree)
    for s in v.symbols:
        if s.name == func_name:
            lines = path.read_text().splitlines()
            return "\n".join(lines[s.start - 1:s.end])
    return None
