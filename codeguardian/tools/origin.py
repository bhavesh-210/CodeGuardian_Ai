"""Bug origin finder (git bisect).

If the project has git history, find the exact commit that introduced the bug:
binary-search the history with `git bisect run`, using today's failing test as the
judge. The guilty commit's diff is given to the LLM as context and shown in the
report ("Bug introduced in a3f9c 'refactor parser'"). Fully deterministic, no LLM.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

from .inspector import is_test_file, python_files
from .sandbox import Sandbox, add_worktree, remove_worktree, run, user_commits

CHECKER = Path(__file__).with_name("bisect_check.py")


def _snapshot_tests(sb: Sandbox, dest: Path) -> None:
    """Copy the current test files (and conftest) so older commits are judged by today's tests."""
    for p in python_files(sb.repo):
        rel = p.relative_to(sb.repo)
        if is_test_file(str(rel)):
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(p, target)
    for extra in ("pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini"):
        if (sb.repo / extra).exists():
            shutil.copy(sb.repo / extra, dest / extra)


def find_origin(sb: Sandbox, nodeid: str, timeout_per_run: int = 60, total_timeout: int = 300) -> dict | None:
    commits = user_commits(sb)
    if len(commits) < 2:
        return None  # no history to search
    oldest, newest = commits[-1][0], commits[0][0]
    snap = sb.root / "bisect_tests"
    if snap.exists():
        shutil.rmtree(snap)
    snap.mkdir()
    _snapshot_tests(sb, snap)
    wt = add_worktree(sb, "bisect", newest)
    check = [sys.executable, str(CHECKER), str(snap), nodeid, str(timeout_per_run),
             str(sb.root), sb.python, sb.docker_image]
    try:
        # the oldest commit must be "good", otherwise the bug has always been there
        run(["git", "checkout", "-q", oldest], cwd=wt)
        first = run(check, cwd=wt, timeout=timeout_per_run + 45)
        if first.returncode == 125:
            return {"found": False, "reason": "Could not run the selected test on the oldest commit: " + first.output[-300:]}
        if first.returncode != 0:
            return {"found": False, "reason": "The test already fails on the oldest commit; the bug has been there "
                                              "since the start (or the test needs newer code)."}
        run(["git", "checkout", "-q", newest], cwd=wt)
        latest = run(check, cwd=wt, timeout=timeout_per_run + 45)
        if latest.returncode != 1:
            return {"found": False, "reason": "The selected test did not reproduce the failure on the latest "
                                              "tracked commit. " + latest.output[-300:]}
        run(["git", "bisect", "start", newest, oldest], cwd=wt)
        res = run(["git", "bisect", "run", *check], cwd=wt, timeout=total_timeout)
        out = res.output
        # Don't parse the message: newer git words it "first 'bad' commit". When bisect run
        # succeeds, refs/bisect/bad points at the first bad commit on every git version.
        bad = run(["git", "rev-parse", "--verify", "-q", "refs/bisect/bad"], cwd=wt).stdout.strip()
        if res.returncode != 0 or "first" not in out or not bad:
            return {"found": False, "reason": "git bisect could not isolate one commit: " + out[-300:]}
        sha = bad
        info = run(["git", "show", "-s", "--format=%h%x09%s%x09%an%x09%ad", "--date=short", sha], cwd=wt).stdout.strip()
        short, subject, author, date = (info.split("\t") + ["", "", "", ""])[:4]
        diff = run(["git", "show", "--format=", "--unified=2", sha, "--", "*.py"], cwd=wt).stdout
        return {"found": True, "sha": sha, "short": short, "subject": subject, "author": author, "date": date,
                "commits_searched": len(commits), "diff": diff[:3000]}
    finally:
        run(["git", "bisect", "reset"], cwd=wt)
        remove_worktree(sb, wt)
