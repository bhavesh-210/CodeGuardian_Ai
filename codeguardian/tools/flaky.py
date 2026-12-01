"""Feature 17 - Flaky test detector.

Before any fix, every failing test is re-run a few times. A test that passes
on some runs is flaky: it is reported, not 'fixed', so the agent never edits
good code to chase a random failure.
"""
from __future__ import annotations

from .sandbox import Sandbox
from .test_runner import run_tests


def detect_flaky(sb: Sandbox, failing: list[str], reruns: int = 3, timeout_per_test: int = 10,
                 suite_timeout: int = 300, nodeids: list[str] | None = None) -> dict[str, float]:
    """Look for changing results under the same suite and fixture order."""
    if not failing or reruns <= 0:
        return {}
    passes = {n: 0 for n in failing}
    observations = dict.fromkeys(failing, 1)  # the initial suite failure
    for _ in range(reruns):
        res = run_tests(sb, nodeids=nodeids or None, timeout_per_test=timeout_per_test, suite_timeout=suite_timeout)
        if not res.complete:
            continue
        for nodeid in res.successful:
            if nodeid in passes:
                passes[nodeid] += 1
                observations[nodeid] += 1
        for nodeid in res.failed:
            if nodeid in observations:
                observations[nodeid] += 1
    return {nodeid: round(count / observations[nodeid], 2) for nodeid, count in passes.items() if count}
