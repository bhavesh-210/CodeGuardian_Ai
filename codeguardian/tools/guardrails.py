"""Patch acceptance criteria - rules enforced in code, not just asked for in a prompt.

Pre-test checks (run on the diff before any test runs):
  * no test tampering   - no edits to test files / conftest, no skip/xfail added
  * no repeated patch   - the same diff hash is never tried twice
  * minimal change      - diff must stay under a size limit
  * hard-coding warning - literals from the failing asserts appearing in new code

Post-test checks (run after the full suite):
  * target tests pass   - every originally failing (non-flaky) test now passes
  * no regressions      - every originally passing test still passes
  * static checks clean - no new ruff errors in changed files
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

from .inspector import is_test_file
from .patcher import added_lines, diff_stats

SKIP_PATTERNS = re.compile(r"pytest\.(skip|xfail)|@pytest\.mark\.(skip|skipif|xfail)|unittest\.skip|sys\.exit\(")


@dataclass
class Verdict:
    ok: bool
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def pre_test_check(diff: str, changed: list[str], seen_hashes: list[str], this_hash: str,
                   max_diff_lines: int, failing_literals: set[str] | None = None) -> Verdict:
    v = Verdict(ok=True)
    if not diff.strip():
        v.reasons.append("The patch made no change to the code.")
    tests_touched = [f for f in changed if is_test_file(f)]
    if tests_touched:
        v.reasons.append(f"Patch edits test files {tests_touched}; tests are read-only.")
    new_code = "\n".join(added_lines(diff))
    if SKIP_PATTERNS.search(new_code):
        v.reasons.append("Patch adds a skip / xfail / exit, which would hide the failure instead of fixing it.")
    if this_hash in seen_hashes:
        v.reasons.append("This exact patch was already tried in an earlier attempt.")
    a, r = diff_stats(diff)
    if a + r > max_diff_lines:
        v.reasons.append(f"Patch changes {a + r} lines (limit {max_diff_lines}); keep the fix minimal.")
    for lit in failing_literals or set():
        if lit and lit in new_code:
            v.warnings.append(f"New code contains the literal {lit} from the failing test (possible hard-coding).")
    v.ok = not v.reasons
    return v


def post_test_check(baseline_passed: list[str], target_failing: list[str], now_passed: list[str],
                    now_failed: list[str], collection_error: str, ruff_before: int, ruff_after: int,
                    *, run_error: str = "", flaky=()) -> Verdict:
    v = Verdict(ok=True)
    passed = set(now_passed)
    if collection_error:
        v.reasons.append("Tests could not be collected after the patch (syntax or import error).")
    elif run_error:
        v.reasons.append(f"Test run did not complete: {run_error}")
    still_failing = [t for t in target_failing if t not in passed]
    if still_failing:
        v.reasons.append(f"{len(still_failing)} target test(s) still fail: {still_failing[:5]}")
    regressions = [t for t in baseline_passed if t not in passed]
    if regressions:
        v.reasons.append(f"Regression: {len(regressions)} previously passing test(s) now fail: {regressions[:5]}")
    unexpected = new_failures(now_failed, baseline_passed, target_failing, flaky)
    if unexpected:
        v.reasons.append(f"Regression: {len(unexpected)} new test failure(s): {unexpected[:5]}")
    if ruff_after > ruff_before:
        v.reasons.append(f"Patch adds {ruff_after - ruff_before} new lint error(s) (ruff).")
    v.ok = not v.reasons
    return v


def new_failures(failed: list[str], protected: list[str], targets: list[str], flaky) -> list[str]:
    known = set(protected) | set(targets) | set(flaky)
    return [test for test in failed if test not in known]


def literals_from_tests(repo: Path, nodeids: list[str]) -> set[str]:
    """Distinctive literals used in the failing tests' asserts (for the hard-coding check)."""
    lits: set[str] = set()
    for nodeid in nodeids:
        file, _, name = nodeid.partition("::")
        name = name.split("[")[0].split("::")[-1]
        try:
            tree = ast.parse((repo / file).read_text())
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Assert):
                        for c in ast.walk(sub.test):
                            if isinstance(c, ast.Constant):
                                if isinstance(c.value, str) and len(c.value) >= 4:
                                    lits.add(repr(c.value))
                                elif isinstance(c.value, (int, float)) and not isinstance(c.value, bool) and abs(c.value) >= 100:
                                    lits.add(repr(c.value))
    return lits
