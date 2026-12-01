"""Feature 12 (reproduction test) + issue-to-test.

A generated test is only kept if it is *proven* useful:
  * reproduction test (after a fix): must FAIL on the original code and PASS on the fixed code
  * issue test (before a fix):       must FAIL on the current code (it reproduces the issue)
"""
from __future__ import annotations

import ast
import re
import shutil
from pathlib import Path

from .sandbox import Sandbox
from .test_runner import TestResult, run_tests


def extract_test_code(text: str) -> str:
    m = re.search(r"```(?:python)?\s*\n(.*?)```", text, re.DOTALL)
    return (m.group(1) if m else text).strip() + "\n"


def tests_dir(repo: Path, preferred_tests: list[str] | None = None) -> str:
    for nodeid in preferred_tests or []:
        file = (repo / nodeid.split("::", 1)[0]).resolve()
        if file.is_file() and file.is_relative_to(repo.resolve()):
            return str(file.parent.relative_to(repo.resolve()))
    for name in ("tests", "test"):
        if (repo / name).is_dir():
            return name
    return ""


def _valid_test_module(code: str) -> str | None:
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return f"syntax error: {e}"
    if not any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test") for n in ast.walk(tree)):
        return "no test functions found"
    return None


def _call_failures(result: TestResult) -> set[str]:
    return {failure.nodeid for failure in result.failures if failure.phase == "call"}


def verify_repro(sb: Sandbox, code: str, filename: str, timeout_per_test: int = 10,
                 suite_timeout: int = 300, preferred_tests: list[str] | None = None) -> dict:
    """Keep the test in the fixed repo only if it fails on baseline and passes on the fix."""
    problem = _valid_test_module(code)
    if problem:
        return {"status": "rejected", "reason": problem}
    rel = str(Path(tests_dir(sb.repo, preferred_tests)) / filename)
    fixed_path, base_path = sb.repo / rel, sb.baseline / rel
    if fixed_path.exists() or base_path.exists():
        return {"status": "rejected", "reason": "the generated test path already exists"}
    fixed_path.parent.mkdir(parents=True, exist_ok=True)
    base_path.parent.mkdir(parents=True, exist_ok=True)
    keep = False
    try:
        fixed_path.write_text(code)
        base_path.write_text(code)
        before = run_tests(sb, nodeids=[rel], timeout_per_test=timeout_per_test, suite_timeout=suite_timeout,
                           cwd=sb.baseline)
        if not before.complete:
            return {"status": "rejected", "reason": "the new test could not run on the original code"}
        failures = _call_failures(before)
        if not failures:
            return {"status": "rejected", "reason": "the new test did not fail during execution on the original code"}
        after = run_tests(sb, nodeids=[rel], timeout_per_test=timeout_per_test, suite_timeout=suite_timeout)
        if not after.all_green or len(after.passed) != after.total or not failures.issubset(after.passed):
            return {"status": "rejected", "reason": "the same generated tests did not all pass on the fixed code"}
        keep = True
        return {"status": "added", "path": rel, "tests": after.passed, "code": code}
    finally:
        base_path.unlink(missing_ok=True)
        if not keep:
            fixed_path.unlink(missing_ok=True)


def add_issue_test(sb: Sandbox, code: str, filename: str, timeout_per_test: int = 10,
                   suite_timeout: int = 300, preferred_tests: list[str] | None = None) -> dict:
    """Add an LLM-written test that reproduces an issue; keep it only if it fails now."""
    problem = _valid_test_module(code)
    if problem:
        return {"status": "rejected", "reason": problem}
    rel = str(Path(tests_dir(sb.repo, preferred_tests)) / filename)
    path = sb.repo / rel
    if path.exists():
        return {"status": "rejected", "reason": "the generated test path already exists"}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(code)
    keep = False
    try:
        res = run_tests(sb, nodeids=[rel], timeout_per_test=timeout_per_test, suite_timeout=suite_timeout)
        if not res.complete:
            detail = res.collection_error or res.run_error
            return {"status": "rejected", "reason": "the issue test could not run: " + detail[-300:]}
        failures = _call_failures(res)
        if not failures:
            return {"status": "rejected", "reason": "the issue was not reproduced during test execution"}

        suite = run_tests(sb, timeout_per_test=timeout_per_test, suite_timeout=suite_timeout)
        if not suite.complete or not failures.issubset(_call_failures(suite)):
            return {"status": "rejected", "reason": "the failure did not reproduce in the full suite"}

        # Make it part of the starting point in both checkouts.
        added = sb.git("add", "--", rel)
        if added.returncode != 0 or sb.git("commit", "-q", "-m",
                                          "CodeGuardian: failing test that reproduces the issue").returncode != 0:
            sb.git("reset", "-q", "--", rel)
            return {"status": "rejected", "reason": "could not record the issue test in the sandbox"}
        (sb.baseline / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(path, sb.baseline / rel)
        keep = True
        return {"status": "added", "path": rel, "tests": sorted(failures), "code": code}
    finally:
        if not keep:
            path.unlink(missing_ok=True)
