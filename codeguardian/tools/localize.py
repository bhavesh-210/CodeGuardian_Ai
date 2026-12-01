"""Feature 8 - Coverage-based fault localization (Ochiai).

Runs the tests under coverage.py with per-test contexts, then scores every
source line:

    ochiai(s) = failed(s) / sqrt(total_failed * (failed(s) + passed(s)))

A line executed by many failing tests and few passing tests scores high.
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path

from .inspector import is_test_file
from .sandbox import Sandbox
from .test_runner import isolation_args


def _test_from_context(ctx: str) -> str:
    # pytest-cov style context: "tests/test_x.py::test_a|run"
    return ctx.split("|")[0]


def ochiai(failed_s: int, passed_s: int, total_failed: int) -> float:
    denom = math.sqrt(total_failed * (failed_s + passed_s))
    return failed_s / denom if denom else 0.0


def localize(sb: Sandbox, failing: list[str], passing: list[str], top_n: int = 8,
             timeout_per_test: int = 10, suite_timeout: int = 300) -> list[dict]:
    """Return the top-N suspicious source lines: [{file, line, score, code}]."""
    return localize_full(sb, failing, passing, top_n, timeout_per_test, suite_timeout)["suspicious"]


def localize_full(sb: Sandbox, failing: list[str], passing: list[str], top_n: int = 8,
                  timeout_per_test: int = 10, suite_timeout: int = 300) -> dict:
    """Top-N suspicious lines, plus each failing test's own most suspicious line
    ({"suspicious": [...], "per_test": {nodeid: {file, line, score}}})."""
    empty = {"suspicious": [], "per_test": {}}
    if not failing:
        return empty
    out_dir = sb.repo / ".codeguardian"
    out_dir.mkdir(exist_ok=True)
    data_file = out_dir / ".coverage"
    json_file = out_dir / "coverage.json"
    for f in (data_file, json_file):
        if f.exists():
            f.unlink()

    # ctrace: the sys.monitoring core (default on Python 3.14+) records only the first
    # test context per line, which would break per-test Ochiai scoring.
    env = {"COVERAGE_FILE": str(data_file), "COVERAGE_CORE": "ctrace"}
    sb.exec(["-m", "pytest", "-q", "-p", "no:cacheprovider", *isolation_args(sb.repo), f"--timeout={timeout_per_test}",
             "--cov=.", "--cov-context=test", "--cov-report=", *sb.test_paths.split()], cwd=sb.repo,
            timeout=suite_timeout, env=env)
    if not data_file.exists():
        # pytest-cov not installed: fall back to coverage's own dynamic contexts
        sb.exec(["-m", "coverage", "run", "--source=.", "--context=test", "-m", "pytest", "-q",
                 "-p", "no:cacheprovider", *isolation_args(sb.repo), f"--timeout={timeout_per_test}",
                 *sb.test_paths.split()], cwd=sb.repo, timeout=suite_timeout, env=env)
    if not data_file.exists():
        return empty
    sb.exec(["-m", "coverage", "json", "--show-contexts", "-o", str(json_file)], cwd=sb.repo, timeout=120, env=env)
    if not json_file.exists():
        return empty

    data = json.loads(json_file.read_text())
    failing_set, passing_set = set(failing), set(passing)
    total_failed = len(failing_set)
    scored = []
    per_test: dict[str, tuple] = {}
    for rel, info in data.get("files", {}).items():
        rel_norm = str(Path(rel))
        if is_test_file(rel_norm) or rel_norm.startswith(".codeguardian"):
            continue
        contexts = info.get("contexts", {})
        for line_str, ctxs in contexts.items():
            tests = {_test_from_context(c) for c in ctxs if c}
            f_s = sum(1 for t in tests if t in failing_set)
            p_s = sum(1 for t in tests if t in passing_set)
            if f_s == 0:
                continue
            score = ochiai(f_s, p_s, total_failed)
            scored.append((score, rel_norm, int(line_str), f_s, p_s))
            for t in tests & failing_set:
                best = per_test.get(t)
                if best is None or (score, -p_s) > (best[0], -best[3]):
                    per_test[t] = (score, rel_norm, int(line_str), p_s)

    scored.sort(key=lambda x: (-x[0], x[1], x[2]))
    results = []
    file_cache: dict[str, list[str]] = defaultdict(list)
    for score, rel, line, f_s, p_s in scored[:top_n]:
        if rel not in file_cache:
            try:
                file_cache[rel] = (sb.repo / rel).read_text().splitlines()
            except OSError:
                file_cache[rel] = []
        lines = file_cache[rel]
        code = lines[line - 1].strip() if 0 < line <= len(lines) else ""
        results.append({"file": rel, "line": line, "score": round(score, 3),
                        "failed_hits": f_s, "passed_hits": p_s, "code": code})
    return {"suspicious": results,
            "per_test": {t: {"file": f, "line": ln, "score": round(sc, 3)} for t, (sc, f, ln, _) in per_test.items()}}
