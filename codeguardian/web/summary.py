"""Turns the agent's state into what the page shows: stages, verdict, proof, review."""
from __future__ import annotations

from ..report import source_only
from ..tools.patcher import diff_stats

# The five stages people see, and which agent steps belong to each
STAGES = [
    ("find", "Find", ["setup", "run_tests", "write_issue_test"]),
    ("diagnose", "Diagnose", ["localize", "hypothesize", "investigate"]),
    ("fix", "Fix", ["generate_candidates", "select_candidate", "validate_patch", "apply_and_test", "reflect", "checkpoint"]),
    ("prove", "Prove", ["impact", "repro_test", "test_strength"]),   # "report" runs on every path, so it isn't a stage
    ("review", "Review", ["human_review", "open_pr"]),
]


def proof(state: dict) -> list[dict]:
    """Each piece of evidence behind the fix: {status: pass|fail|warn|info, title, detail}."""
    items = []
    base, after = state.get("baseline") or {}, state.get("after") or {}
    if after:
        items.append({"status": "pass" if not after.get("failed") else "fail", "title": "Every test passes",
                      "detail": f"{len(after.get('passed', []))} of {len(after.get('passed', [])) + len(after.get('failed', []))}"
                                f" pass now; {len(base.get('failed', []))} were failing."})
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
        items.append({"status": "pass" if new == 0 else "fail", "title": "Changes only what it should",
                      "detail": f"Output changed on {changed} of {seen} inputs that worked before; "
                                f"{fixed} crashes fixed, {new} new."})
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
    origin = state.get("origin") or {}
    if origin.get("found"):
        items.append({"status": "info", "title": "Origin found",
                      "detail": f"Introduced in commit {origin['short']} “{origin['subject']}”."})
    return items


def stages(state: dict, busy: bool, waiting: bool, error: str = "") -> list[dict]:
    """todo / active / done / failed for each stage. The current stage is the last one with activity."""
    seen = {e["node"] for e in state.get("log", [])}
    touched = [bool(seen & set(nodes)) for _, _, nodes in STAGES]
    current = max((i for i, t in enumerate(touched) if t), default=0)
    status = state.get("status")
    if waiting:
        current = len(STAGES) - 1
    out = []
    for i, (key, label, _) in enumerate(STAGES):
        if status == "approved" or i < current:
            st = "done"
        elif i == current:
            if busy or waiting:
                st = "active"
            elif status in ("gave_up", "error") or error:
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
    names = list(dict.fromkeys((base.get("failed") or []) + (base.get("passed") or [])))
    for n in (after.get("passed") or []) + (after.get("failed") or []):
        if n not in names:
            names.append(n)  # e.g. a regression test the agent added
    out = []
    for n in names:
        before = "fail" if n in (base.get("failed") or []) else "pass" if n in (base.get("passed") or []) else "new"
        if n in flaky:
            before = "flaky"
        now = None
        if after:
            now = "pass" if n in (after.get("passed") or []) else "fail" if n in (after.get("failed") or []) else None
        out.append({"name": n, "short": n.split("::")[-1], "before": before, "after": now})
    return out


def summarize(state: dict, busy: bool, waiting: bool, error: str, usage: dict, demo: bool, source: str) -> dict:
    status = state.get("status") or ("running" if busy else "starting")
    if error:
        status = "error"
    base, after = state.get("baseline") or {}, state.get("after") or {}
    show_fix = status in ("fixed", "approved", "rejected")
    return {
        "status": status, "busy": busy, "waiting": waiting, "error": error, "demo": demo, "source": source,
        "stages": stages(state, busy, waiting, error),
        "tests": tests(state),
        "failing_before": len(base.get("failed", [])) if base and (base.get("passed") or base.get("failed")) else None,
        "failing_after": len(after.get("failed", [])) if after else None,
        "total_tests": (len(base.get("passed", [])) + len(base.get("failed", []))) if base else None,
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
