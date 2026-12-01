"""Shared state passed between LangGraph nodes. Everything is plain JSON-friendly data,
so runs can be checkpointed, paused for human review, and resumed."""
from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, TypedDict

Status = Literal["running", "fixed", "gave_up", "nothing_to_fix", "no_tests", "tests_passed", "tests_failed",
                 "approved", "rejected", "error", "diagnosed"]


class Attempt(TypedDict, total=False):
    number: int
    diff: str
    diff_hash: str
    outcome: str              # short label, e.g. "2 target tests still fail"
    details: str
    reflection: str
    failing_after: int        # failing tests after this patch (-1 if tests did not run)
    signatures: list[str]     # failure fingerprints after this patch


def merge_candidates(old: list | None, new: list) -> list:
    """Reducer for parallel candidate results. A leading "__reset__" starts a fresh attempt."""
    if new and new[0] == "__reset__":
        return list(new[1:])
    return (old or []) + new


class AgentState(TypedDict, total=False):
    source: str                         # local path or GitHub URL
    issue: str                          # optional bug report text (issue-to-test mode)
    issue_test: dict[str, Any]          # the generated failing test, if any
    origin: dict[str, Any]              # git bisect result: commit that introduced the bug
    sandbox: dict[str, Any]             # serialized Sandbox
    baseline: dict[str, Any]            # TestResult at intake
    flaky: dict[str, float]             # nodeid -> pass rate
    targets: list[str]                  # failing, non-flaky tests still to fix
    bugs: list[dict]                    # the scan's bug list: file, line, cause, failing tests, evidence
    bugs_path: str                      # BUGS.md written by the scan
    scan_done: bool                     # the bug list was shown (the repair loop skips the scan)
    deferred: list[str]                 # failing tests of bugs the user chose not to fix
    protected: list[str]                # tests that must keep passing (originally passing + fixed by checkpoints)
    start_sha: str                      # commit the run started from (diffs and the patch are measured from here)
    checkpoints: list[dict]             # partial fixes kept along the way
    pending_partial: dict[str, Any]     # set when an attempt fixed some (not all) failing tests and broke nothing
    failures: list[dict]                # structured failures of the targets
    suspicious: list[dict]              # Ochiai-ranked lines
    per_test: dict[str, dict]           # each failing test's own most suspicious line
    context: list[dict]                 # AST-selected code snippets
    hypotheses: list[dict]              # ranked root-cause theories (+ probe verdicts)
    probes: list[dict]                  # probe scripts and their output
    candidate_answers: list[str]        # raw LLM answers for this attempt (best-of-N)
    candidates: Annotated[list, merge_candidates]   # results of testing each candidate in parallel
    tried_hashes: list[str]             # every patch hash evaluated so far
    candidate_table: dict[str, Any]     # how the best-of-N candidates compared
    root_cause_hint: str                # the fixer's ROOT CAUSE line
    candidate_diff: str
    candidate_hash: str
    candidate_files: list[str]
    pending_outcome: str                # why the current candidate was rejected
    pending_details: str
    pending_failing_after: int
    pending_signatures: list[str]
    pending_targets_ok: bool
    warnings: list[str]
    attempts: list[Attempt]
    attempt_no: int
    after: dict[str, Any]               # TestResult after the accepted fix
    impact: list[dict]
    repro: dict[str, Any]               # reproduction test result
    mutation: dict[str, Any]            # test strength (mutation testing) result
    explanation: str
    confidence: str
    confidence_reasons: list[str]
    report: str
    report_path: str
    reviewer_note: str
    review: dict[str, Any]
    pr: dict[str, Any]
    status: Status
    stop_reason: str
    log: Annotated[list[dict], operator.add]   # event stream for the dashboard
