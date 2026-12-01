"""Test strength check (mutation testing on the fixed lines).

After a fix passes, small deliberate bugs ("mutants") are put into the lines the fix
changed: `<` becomes `<=`, `+` becomes `-`, a constant n becomes n+1, and so on.
The test suite is run against each mutant. If the tests still pass, that mutant
"survived": the tests cannot tell the fix apart from a broken version of it, so
"tests pass" proves less than it seems.
"""
from __future__ import annotations

import ast
import copy
import re
from pathlib import Path

from .inspector import is_test_file
from .sandbox import Sandbox
from .test_runner import run_tests

COMPARE_SWAP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt,
                ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Is: ast.IsNot, ast.IsNot: ast.Is,
                ast.In: ast.NotIn, ast.NotIn: ast.In}
BINOP_SWAP = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.FloorDiv, ast.FloorDiv: ast.Mult,
              ast.Div: ast.Mult, ast.Mod: ast.FloorDiv}
BOOL_SWAP = {ast.And: ast.Or, ast.Or: ast.And}
SYMBOL = {ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=", ast.Eq: "==", ast.NotEq: "!=",
          ast.Is: "is", ast.IsNot: "is not", ast.In: "in", ast.NotIn: "not in", ast.Add: "+",
          ast.Sub: "-", ast.Mult: "*", ast.FloorDiv: "//", ast.Div: "/", ast.Mod: "%",
          ast.And: "and", ast.Or: "or"}


def changed_lines(diff: str) -> dict[str, set[int]]:
    """New-side line numbers touched by a unified diff, per file."""
    out: dict[str, set[int]] = {}
    current, line_no = None, 0
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[4:].strip()
            current = path[2:] if path.startswith("b/") else None
            continue
        m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
        if m:
            line_no = int(m.group(1))
            continue
        if current is None or line.startswith("---"):
            continue
        if line.startswith("+"):
            out.setdefault(current, set()).add(line_no)
            line_no += 1
        elif line.startswith("-"):
            out.setdefault(current, set()).add(line_no)  # deletion point
        else:
            line_no += 1
    return out


def _mutants_for(tree: ast.Module, lines: set[int]):
    """Yield (description, line, mutate_fn) for nodes on the given lines."""
    for node in ast.walk(tree):
        ln = getattr(node, "lineno", None)
        if ln not in lines:
            continue
        if isinstance(node, ast.Compare):
            for i, op in enumerate(node.ops):
                if type(op) in COMPARE_SWAP:
                    new = COMPARE_SWAP[type(op)]
                    yield (f"`{SYMBOL[type(op)]}` → `{SYMBOL[new]}`", ln,
                           lambda n=node, i=i, new=new: n.ops.__setitem__(i, new()))
        elif isinstance(node, ast.BinOp) and type(node.op) in BINOP_SWAP:
            new = BINOP_SWAP[type(node.op)]
            yield (f"`{SYMBOL[type(node.op)]}` → `{SYMBOL[new]}`", ln,
                   lambda n=node, new=new: setattr(n, "op", new()))
        elif isinstance(node, ast.BoolOp) and type(node.op) in BOOL_SWAP:
            new = BOOL_SWAP[type(node.op)]
            yield (f"`{SYMBOL[type(node.op)]}` → `{SYMBOL[new]}`", ln,
                   lambda n=node, new=new: setattr(n, "op", new()))
        elif isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            yield (f"constant `{node.value}` → `{node.value + 1}`", ln,
                   lambda n=node: setattr(n, "value", n.value + 1))
        elif isinstance(node, ast.Return) and node.value is not None:
            yield ("`return x` → `return None`", ln, lambda n=node: setattr(n, "value", ast.Constant(None)))


def generate_mutants(source: str, lines: set[int], limit: int = 12) -> list[tuple[str, int, str]]:
    """Return [(description, line, mutated_source)]."""
    tree = ast.parse(source)
    count = len(list(_mutants_for(tree, lines)))
    mutants = []
    for idx in range(count):
        t = copy.deepcopy(tree)
        candidates = list(_mutants_for(t, lines))
        if idx >= len(candidates):
            break
        desc, ln, fn = candidates[idx]
        fn()
        try:
            mutated = ast.unparse(ast.fix_missing_locations(t))
        except Exception:  # noqa: BLE001
            continue
        if mutated != ast.unparse(tree):
            mutants.append((desc, ln, mutated))
        if len(mutants) >= limit:
            break
    return mutants


def mutation_check(sb: Sandbox, diff: str, limit: int = 12, timeout_per_test: int = 10,
                   suite_timeout: int = 300, *, flaky=(), nodeids: list[str] | None = None) -> dict:
    """Run the suite against each mutant of the fixed lines. Returns score + survivors."""
    per_file = {f: ls for f, ls in changed_lines(diff).items() if f.endswith(".py") and not is_test_file(f)}
    results, survivors, inconclusive = [], [], []
    budget = limit
    known_flaky = set(flaky)
    for rel, lines in per_file.items():
        path: Path = sb.repo / rel
        original = path.read_text()
        try:
            mutants = generate_mutants(original, lines, budget)
        except SyntaxError:
            continue
        for desc, ln, mutated in mutants:
            path.write_text(mutated)
            try:
                res = run_tests(sb, nodeids=nodeids or None, timeout_per_test=timeout_per_test,
                                suite_timeout=suite_timeout)
            finally:
                path.write_text(original)
            change = {"file": rel, "line": ln, "mutation": desc}
            if not res.complete or not (res.successful or res.failed):
                inconclusive.append({**change, "reason": res.collection_error or res.run_error or "No tests ran."})
                continue
            killed = bool(set(res.failed) - known_flaky)
            results.append({**change, "killed": killed})
            if not killed:
                survivors.append(change)
        budget -= len(mutants)
        if budget <= 0:
            break
    total = len(results)
    killed = sum(r["killed"] for r in results)
    return {"total": total, "killed": killed, "score": round(killed / total, 2) if total else None,
            "survivors": survivors, "results": results, "inconclusive": inconclusive}
