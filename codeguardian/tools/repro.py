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
from .test_runner import run_tests


def extract_test_code(text: str) -> str:
    m = re.search(r"```(?:python)?\s*\n(.*?)```", text, re.DOTALL)
    return (m.group(1) if m else text).strip() + "\n"


def tests_dir(repo: Path) -> str:
    for name in ("tests", "test"):
        if (repo / name).is_dir():
            return name
    return ""


def _valid_test_module(code: str) -> str | None:
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return f"syntax error: {e}"
    if not any(isinstance(n, ast.FunctionDef) and n.name.startswith("test") for n in ast.walk(tree)):
        return "no test functions found"
    return None


def verify_repro(sb: Sandbox, code: str, filename: str, timeout_per_test: int = 10) -> dict:
    """Keep the test in the fixed repo only if it fails on baseline and passes on the fix."""
    problem = _valid_test_module(code)
    if problem:
        return {"status": "rejected", "reason": problem}
    rel = str(Path(tests_dir(sb.repo)) / filename) if tests_dir(sb.repo) else filename
    fixed_path, base_path = sb.repo / rel, sb.baseline / rel
    fixed_path.parent.mkdir(parents=True, exist_ok=True)
    base_path.parent.mkdir(parents=True, exist_ok=True)
    fixed_path.write_text(code)
    base_path.write_text(code)
    try:
        before = run_tests(sb, nodeids=[rel], timeout_per_test=timeout_per_test, cwd=sb.baseline)
        after = run_tests(sb, nodeids=[rel], timeout_per_test=timeout_per_test)
    finally:
        base_path.unlink(missing_ok=True)
        shutil.rmtree(sb.baseline / ".codeguardian", ignore_errors=True)
    if after.collection_error or after.failed or not after.passed:
        fixed_path.unlink(missing_ok=True)
        return {"status": "rejected", "reason": "the new test does not pass on the fixed code"}
    if not before.failed and not before.collection_error:
        fixed_path.unlink(missing_ok=True)
        return {"status": "rejected", "reason": "the new test also passes on the buggy code, so it proves nothing"}
    return {"status": "added", "path": rel, "tests": after.passed, "code": code}


def add_issue_test(sb: Sandbox, code: str, filename: str, timeout_per_test: int = 10) -> dict:
    """Add an LLM-written test that reproduces an issue; keep it only if it fails now."""
    problem = _valid_test_module(code)
    if problem:
        return {"status": "rejected", "reason": problem}
    rel = str(Path(tests_dir(sb.repo)) / filename) if tests_dir(sb.repo) else filename
    path = sb.repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(code)
    res = run_tests(sb, nodeids=[rel], timeout_per_test=timeout_per_test)
    if res.collection_error and not res.failed:
        path.unlink()
        return {"status": "rejected", "reason": "the issue test could not be collected: " + res.collection_error[-300:]}
    if not res.failed:
        path.unlink()
        return {"status": "rejected", "reason": "the issue test passes on the current code, so the issue was not reproduced"}
    # make it part of the starting point: commit it and copy it into the pristine baseline
    sb.git("add", rel)
    sb.git("commit", "-q", "-m", "CodeGuardian: failing test that reproduces the issue")
    (sb.baseline / rel).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(path, sb.baseline / rel)
    return {"status": "added", "path": rel, "tests": res.failed, "code": code}
