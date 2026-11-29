"""Feature 17 - Flaky test detector.

Before any fix, every failing test is re-run a few times. A test that passes
on some runs is flaky: it is reported, not 'fixed', so the agent never edits
good code to chase a random failure.
"""
from __future__ import annotations

from .sandbox import Sandbox
from .test_runner import run_tests


def detect_flaky(sb: Sandbox, failing: list[str], reruns: int = 3, timeout_per_test: int = 10) -> dict[str, float]:
    """Return {nodeid: pass_rate} for failing tests that passed at least once."""
    if not failing or reruns <= 0:
        return {}
    passes = {n: 0 for n in failing}
    for _ in range(reruns):
        res = run_tests(sb, nodeids=failing, timeout_per_test=timeout_per_test)
        for n in res.passed:
            if n in passes:
                passes[n] += 1
    # the original run was a failure, so total runs = reruns + 1
    return {n: round(p / (reruns + 1), 2) for n, p in passes.items() if p > 0}
