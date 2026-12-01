"""Feature 6 + 13 - the final report and the confidence score."""
from __future__ import annotations

from .tools.impact import summarize as impact_summary
from .tools.inspector import is_test_file
from .tools.patcher import diff_stats
from .tools.test_runner import TestResult


def source_only(diff: str) -> str:
    """The part of a diff that touches source files (drops tests the agent added)."""
    chunks = diff.split("diff --git ")
    keep = []
    for chunk in chunks[1:]:
        header = chunk.split("\n", 1)[0]          # "a/path b/path"
        path = header.split(" b/")[-1].strip()
        if not is_test_file(path):
            keep.append("diff --git " + chunk)
    return "".join(keep) if len(chunks) > 1 else diff


def score_confidence(state: dict) -> tuple[str, list[str]]:
    """High / medium / low, with the reasons that set it."""
    reasons, downgrades, hard = [], 0, False
    attempts = state.get("attempt_no", 1)
    a, r = diff_stats(source_only(state.get("candidate_diff", "")))
    files = [f for f in state.get("candidate_files", []) if not is_test_file(f)]

    after = TestResult.from_dict(state.get("after") or {})
    reasons.append(f"Full suite completed ({after.counts()}) with no new test failures or lint errors.")
    if after.failed:
        downgrades += 1
        reasons.append("Previously identified flaky tests still failed during verification.")
    if attempts == 1:
        reasons.append("Fixed on the first attempt.")
    elif attempts >= 3:
        hard = True
        reasons.append(f"Needed {attempts} attempts.")
    else:
        downgrades += 1
        reasons.append(f"Needed {attempts} attempts.")
    if a + r <= 15:
        reasons.append(f"Small diff ({a + r} changed lines).")
    else:
        downgrades += 1
        reasons.append(f"Larger diff ({a + r} changed lines).")
    if len(files) > 2:
        hard = True
        reasons.append(f"Touches {len(files)} files.")
    if state.get("warnings"):
        downgrades += 1
        reasons.extend(state["warnings"])
    if not state.get("hypotheses"):
        downgrades += 1
        reasons.append("No root-cause hypothesis was produced.")

    imp = [i for i in state.get("impact", []) if i.get("status") == "ok" and i.get("meaningful_inputs")]
    if imp:
        new_crashes = sum(i.get("new_crashes", 0) for i in imp)
        ratios = [i["outputs_changed"] / i["previously_ok"] for i in imp if i.get("previously_ok")]
        worst = max(ratios) if ratios else 0.0
        if new_crashes:
            hard = True
            reasons.append(f"Impact analysis: the fix makes {new_crashes} previously working input(s) crash.")
        elif worst > 0.5:
            downgrades += 1
            reasons.append(f"Impact analysis: output changed on {worst:.0%} of previously working inputs for one "
                           "function (broad change, review carefully).")
        else:
            fixed = sum(i.get("crashes_fixed", 0) for i in imp)
            reasons.append(f"Impact analysis: output changed on at most {worst:.0%} of previously working inputs, "
                           f"no new crashes" + (f", {fixed} crashing inputs now work." if fixed else "."))
    else:
        downgrades += 1
        reasons.append("Impact analysis could not compare the changed code.")

    mut = state.get("mutation") or {}
    if mut.get("total"):
        if mut["score"] < 0.5:
            downgrades += 1
            reasons.append(f"Weak tests: they caught only {mut['killed']} of {mut['total']} mutants of the fixed lines, "
                           "so passing tests prove less than usual.")
        else:
            reasons.append(f"Strong tests: they caught {mut['killed']} of {mut['total']} mutants of the fixed lines.")
    repro = state.get("repro") or {}
    if repro.get("status") == "added":
        reasons.append(f"Added a regression test ({repro['path']}) proven to fail before the fix and pass after it.")
    probe_ok = any(h.get("verdict") == "confirmed" for h in state.get("hypotheses", []))
    if probe_ok:
        reasons.append("The root-cause hypothesis was confirmed by a probe in the sandbox.")

    if hard or downgrades >= 3:
        level = "low"
    elif downgrades >= 1:
        level = "medium"
    else:
        level = "high"
    return level, reasons


def _fmt_tests(names: list[str], limit: int = 15) -> str:
    if not names:
        return "- (none)"
    out = [f"- `{n}`" for n in names[:limit]]
    if len(names) > limit:
        out.append(f"- ...and {len(names) - limit} more")
    return "\n".join(out)


def build_report(state: dict, usage: dict) -> str:
    status = state.get("status", "running")
    base = state.get("baseline", {}) or {}
    after = state.get("after", {}) or {}
    title = {"fixed": "Bug fixed", "gave_up": "Could not fix the bug", "nothing_to_fix": "Nothing to fix",
             "no_tests": "No passing or failing tests", "tests_passed": "Tests passed", "tests_failed": "Tests failed",
             "error": "Run failed", "diagnosed": "Bugs found (no code changed)"}.get(status, status)
    lines = [f"# CodeGuardian report: {title}", ""]
    lines.append(f"**Project:** `{state.get('source', '')}`  ")
    if state.get("sandbox"):
        lines.append(f"**Branch:** `{state['sandbox'].get('branch', '')}`  ")
    lines.append(f"**Attempts:** {state.get('attempt_no', 0)}  ")
    if status == "fixed":
        lines.append(f"**Confidence:** {state.get('confidence', '-')}  ")
    lines.append("")

    if status in ("gave_up", "nothing_to_fix", "no_tests", "error", "diagnosed"):
        lines += ["## Why it stopped", "", state.get("stop_reason", ""), ""]

    if state.get("bugs"):
        from .tools.bugs import to_markdown
        lines += ["## " + to_markdown(state["bugs"]).lstrip("# ").replace("\n## ", "\n### "), ""]
        if state.get("deferred"):
            lines += ["Left for later (you chose not to fix these): " + ", ".join(f"`{t}`" for t in state["deferred"]), ""]

    if state.get("explanation"):
        lines += ["## Root cause", "", state["explanation"], ""]

    lines += ["## Tests", "", f"Before: {TestResult.from_dict(base).counts()}.  "]
    if after:
        lines.append(f"After: {TestResult.from_dict(after).counts()}.")
    lines += ["", "Tests that were failing (targets):", _fmt_tests(state.get("targets", [])), ""]
    if status == "tests_failed":
        for failure in base.get("failures", []):
            details = failure.get("longrepr") or f"{failure['exc_type']}: {failure['message']}"
            lines += [f"#### `{failure['nodeid']}` ({failure['phase']})", "", "~~~text", details, "~~~", ""]
    if state.get("flaky"):
        lines += ["Flaky tests (left out of the repair, pass rate shown):"]
        lines += [f"- `{k}`: passed {v:.0%} of runs" for k, v in state["flaky"].items()]
        lines.append("")

    if state.get("suspicious"):
        lines += ["## Fault localization (Ochiai)", "", "| File:line | Score | Code |", "| --- | --- | --- |"]
        for s in state["suspicious"][:5]:
            code = s["code"].replace("|", "\\|")
            lines.append(f"| {s['file']}:{s['line']} | {s['score']} | `{code}` |")
        lines.append("")

    origin = state.get("origin") or {}
    if origin.get("found"):
        lines += ["## Where the bug came from (git bisect)", "",
                  f"Introduced in commit `{origin['short']}` \"{origin['subject']}\" by {origin['author']} on "
                  f"{origin['date']} (searched {origin['commits_searched']} commits).", ""]

    if state.get("issue_test"):
        it = state["issue_test"]
        lines += ["## Issue reproduction", "", f"Issue: {state.get('issue', '')[:500]}", ""]
        if it.get("status") == "added":
            lines.append(f"Wrote `{it['path']}`, which failed on the original code as the issue describes.")
        else:
            lines.append(f"Could not reproduce: {it.get('reason', '')}")
        lines.append("")

    if state.get("hypotheses"):
        lines += ["## Hypotheses considered", ""]
        for i, h in enumerate(state["hypotheses"], 1):
            verdict = f" **[{h['verdict']}]** {h.get('why', '')}" if h.get("verdict") else ""
            lines.append(f"{i}. {h.get('cause', '')} ({h.get('location', '')}){verdict}")
        lines.append("")

    if status == "fixed":
        lines += ["## The fix", "", f"Files changed: {', '.join(state.get('candidate_files', []))}", "",
                  "```diff", state.get("candidate_diff", "").strip(), "```", ""]
        ct = state.get("candidate_table") or {}
        if len(ct.get("rows", [])) > 1:
            lines += ["## Candidate fixes compared (best-of-N)", "",
                      "| # | Applied | Guardrails | Target tests fixed | Regressions | Lines | Note |",
                      "| --- | --- | --- | --- | --- | --- | --- |"]
            for r in ct["rows"]:
                mark = " (picked)" if r["candidate"] == ct["picked"] else ""
                lines.append(f"| {r['candidate']}{mark} | {r['applied']} | {r['guardrails']} | {r['targets_fixed']} | "
                             f"{r['regressions']} | {r['lines']} | {r['note'].replace('|', '/')} |")
            lines.append("")
        lines += ["## Fix impact analysis", "", impact_summary(state.get("impact", [])), ""]
        repro = state.get("repro") or {}
        if repro:
            lines += ["## Regression test", ""]
            if repro.get("status") == "added":
                lines.append(f"Added `{repro['path']}`: it fails on the original code and passes on the fix.")
            else:
                lines.append(f"Not added: {repro.get('reason', '')}")
            lines.append("")
        mut = state.get("mutation") or {}
        if mut.get("total") or mut.get("inconclusive"):
            lines += ["## Test strength (mutation testing)", "",
                      f"The test suite caught {mut['killed']} of {mut['total']} small deliberate bugs placed in the "
                      "fixed lines."]
            if mut.get("inconclusive"):
                lines.append(f"Mutants with inconclusive results: {len(mut['inconclusive'])}.")
            if mut["survivors"]:
                lines.append("Mutants the tests did NOT catch (consider adding tests for these):")
                lines += [f"- {m['file']}:{m['line']} {m['mutation']}" for m in mut["survivors"]]
            lines.append("")
        lines += ["## Why this confidence level", ""] + [f"- {r}" for r in state.get("confidence_reasons", [])] + [""]

    failed_attempts = [a for a in state.get("attempts", []) if a.get("outcome") != "passed all checks"]
    if failed_attempts:
        lines += ["## Attempts before the final fix" if status == "fixed" else "## Attempts", ""]
        for a in failed_attempts:
            lines.append(f"**Attempt {a['number']}:** {a['outcome']}  ")
            if a.get("reflection"):
                lines.append(f"Reflection: {a['reflection']}")
            lines.append("")

    lines += ["## Cost", "",
              f"LLM calls: {usage.get('calls', 0)}, tokens: {usage.get('prompt_tokens', 0)} in / "
              f"{usage.get('completion_tokens', 0)} out, LLM time: {usage.get('seconds', 0)}s, "
              f"providers: {usage.get('by_provider', {})}", ""]
    return "\n".join(lines)
