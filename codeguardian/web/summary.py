"""Turns the agent's state into what the page shows: stages, verdict, proof, review."""
from __future__ import annotations

from ..report import source_only
from ..tools.patcher import diff_stats
from ..tools.test_runner import TestResult

# The five stages people see, and which agent steps belong to each
STAGES = [
    ("find", "Find", ["setup", "run_tests", "write_issue_test"]),
    ("diagnose", "Diagnose", ["localize", "hypothesize", "investigate", "diagnose", "choose_bugs"]),
    ("fix", "Fix", ["generate_candidates", "select_candidate", "validate_patch", "apply_and_test", "reflect", "checkpoint"]),
    ("prove", "Prove", ["impact", "repro_test", "test_strength"]),   # "report" runs on every path, so it isn't a stage
    ("review", "Review", ["human_review", "open_pr"]),
]


def proof(state: dict) -> list[dict]:
    """Each piece of evidence behind the fix: {status: pass|fail|warn|info, title, detail}."""
    items = []
    base, after = state.get("baseline") or {}, state.get("after") or {}
    if after:
        result = TestResult.from_dict(after)
        remaining = set(result.failed)
        deferred = remaining & set(state.get("deferred", []))   # bugs the user chose not to fix this time
        if not result.complete or (remaining - set(state.get("flaky", {})) - deferred):
            status, title = "fail", "Test verification failed"
        elif remaining - deferred:
            status, title = "warn", "Known flaky tests still fail"
        elif len(result.passed) == result.total:
            status, title = "pass", "Every test passes"
        else:
            status, title = "pass", "Test suite verified"
        detail = f"{result.counts()}. {len(base.get('failed', []))} were failing before the fix."
        if deferred:
            n = len(deferred)
            detail += f" Still failing: {n} test{'s' if n != 1 else ''} for the bug{'s' if n != 1 else ''} you chose not to fix."
        items.append({"status": status, "title": title, "detail": detail})
    lines = sum(diff_stats(source_only(state.get("candidate_diff", ""))))
    items.append({"status": "pass", "title": "No cheating",
                  "detail": f"Tests untouched, nothing that passed broke, {lines} lines changed."})
    hyps = state.get("hypotheses") or []
    if any(h.get("verdict") == "confirmed" for h in hyps):
        items.append({"status": "pass", "title": "Cause confirmed",
                      "detail": "A probe in the sandbox confirmed it before the fix was written."})
    elif hyps:
        items.append({"status": "info", "title": "Cause not probed", "detail": "The cause was not checked with a probe."})
    imp = [i for i in state.get("impact") or [] if i.get("status") == "ok"]
    if imp:
        changed = sum(i["outputs_changed"] for i in imp)
        seen = sum(i["previously_ok"] for i in imp)
        fixed = sum(i["crashes_fixed"] for i in imp)
        new = sum(i["new_crashes"] for i in imp)
        if seen or fixed or new:
            items.append({"status": "pass" if new == 0 else "fail", "title": "Changes only what it should",
                          "detail": f"Output changed on {changed} of {seen} inputs that worked before; "
                                    f"{fixed} crashes fixed, {new} new."})
        else:
            items.append({"status": "info", "title": "Side effects not measured",
                          "detail": "Random inputs could not call the changed function in a useful way, "
                                    "so old and new code were not compared. The full test suite still ran."})
    repro = state.get("repro") or {}
    if repro.get("status") == "added":
        items.append({"status": "pass", "title": "Guarded against regressions",
                      "detail": f"New test {repro['path']} fails on the old code and passes now."})
    elif repro:
        items.append({"status": "info", "title": "No regression test", "detail": repro.get("reason", "")})
    mut = state.get("mutation") or {}
    if mut.get("total"):
        items.append({"status": "pass" if mut["score"] >= 0.5 else "warn", "title": "Tests are strong enough",
                      "detail": f"They caught {mut['killed']} of {mut['total']} bugs planted in the fixed lines."})
    elif mut:
        items.append({"status": "info", "title": "Test strength not measured",
                      "detail": "The mutation check could not finish for any planted bug." if mut.get("inconclusive")
                                else "The changed lines gave no place to plant a bug (for example, only a pattern changed)."})
    origin = state.get("origin") or {}
    if origin.get("found"):
        items.append({"status": "info", "title": "Origin found",
                      "detail": f"Introduced in commit {origin['short']} “{origin['subject']}”."})
    return items


def stages(state: dict, busy: bool, waiting: bool, error: str = "", waiting_for: str = "review") -> list[dict]:
    """todo / active / done / failed for each stage. The current stage is the last one with activity."""
    seen = {e["node"] for e in state.get("log", [])}
    touched = [bool(seen & set(nodes)) for _, _, nodes in STAGES]
    current = max((i for i, t in enumerate(touched) if t), default=0)
    status = state.get("status")
    if waiting:
        current = 1 if waiting_for == "bugs" else len(STAGES) - 1
    out = []
    for i, (key, label, _) in enumerate(STAGES):
        if status == "approved" or i < current:
            st = "done"
        elif i == current:
            if busy or waiting:
                st = "active"
            elif status in ("gave_up", "error", "no_tests", "tests_failed") or error:
                st = "failed"
            else:
                st = "done"
        else:
            st = "todo"
        out.append({"key": key, "label": label, "state": st})
    return out


def explain_stop(reason: str) -> tuple[str, str]:
    """A one-line, plain explanation of why the agent stopped, plus the raw details."""
    import re

    if not reason:
        return "", ""
    if "could not be collected" in reason:
        errors = re.findall(r"\b(\w+(?:Error|Exception)): ([^\n]+)", reason)
        last = f"{errors[-1][0]}: {errors[-1][1].strip()}" if errors else "an import or syntax error"
        return (f"Your tests can't even start ({last}). Fix that first, for example by installing the missing "
                "package, then run again.", reason)
    first = reason.strip().split("\n")[0]
    return first, reason if reason.strip() != first else ""


def tests(state: dict) -> list[dict]:
    """Every test with its result before and after the fix (for the test bench grid)."""
    base, after = state.get("baseline") or {}, state.get("after") or {}
    flaky = state.get("flaky") or {}
    labels = {"failed": "fail", "passed": "pass", "skipped": "skipped", "xfailed": "xfailed", "xpassed": "xpassed"}

    def outcomes(result: dict) -> dict:
        return {name: label for field, label in labels.items() for name in result.get(field, [])}

    before, now = outcomes(base), outcomes(after)
    return [{"name": name, "short": name.rsplit("::", 1)[-1],
             "before": "flaky" if name in flaky else before.get(name, "new"),
             "after": now.get(name, "not_run") if after else None}
            for name in dict.fromkeys([*before, *now])]


def summarize(state: dict, busy: bool, waiting: bool, error: str, usage: dict, demo: bool, source: str,
              *, test_only: bool = False, waiting_for: str = "") -> dict:
    status = state.get("status") or ("running" if busy else "starting")
    if error:
        status = "error"
    base, after = state.get("baseline") or {}, state.get("after") or {}
    show_fix = status in ("fixed", "approved", "rejected")
    progress = stages(state, busy, waiting, error, waiting_for or "review")
    if test_only:
        progress = [{**progress[0], "label": "Test"}]
    return {
        "status": status, "busy": busy, "waiting": waiting, "error": error, "demo": demo, "source": source,
        "waiting_for": waiting_for if waiting else "",
        "bugs": state.get("bugs", []), "deferred": state.get("deferred", []),
        "test_only": test_only, "stages": progress,
        "tests": tests(state),
        "failing_before": len(base.get("failed", [])) if base and (base.get("passed") or base.get("failed")) else None,
        "failing_after": len(after.get("failed", [])) if after else None,
        "total_tests": TestResult.from_dict(base).total if base else None,
        "attempts": state.get("attempt_no", 0),
        "confidence": state.get("confidence") if state.get("confidence") not in (None, "none") else None,
        "confidence_reasons": state.get("confidence_reasons", []),
        "proof": proof(state) if show_fix else [],
        "explanation": state.get("explanation", "") if show_fix else "",
        "diff": state.get("candidate_diff", "") if show_fix else "",
        "files": state.get("candidate_files", []) if show_fix else [],
        "stop_reason": explain_stop(state.get("stop_reason", ""))[0],
        "stop_detail": explain_stop(state.get("stop_reason", ""))[1],
        "pr": state.get("pr") or {},
        "has_report": bool(state.get("report")),
        "usage": usage,
    }
