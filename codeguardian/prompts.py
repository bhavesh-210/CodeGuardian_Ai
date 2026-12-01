"""All prompts in one place, so they are easy to tune and to show in the viva."""
from __future__ import annotations

SYSTEM = (
    "You are CodeGuardian, an autonomous Python debugging agent. You fix the root cause of "
    "failing tests with the smallest correct change to the source code. Rules you must follow:\n"
    "1. Never edit test files (tests/, test_*.py, *_test.py, conftest.py). Tests are the specification.\n"
    "2. Never add pytest.skip, xfail, or special cases for the exact test inputs.\n"
    "3. Keep the change minimal; do not refactor unrelated code.\n"
    "4. Keep the existing code style and indentation."
)


def _failures_block(failures: list[dict], limit: int = 5) -> str:
    out = []
    for f in failures[:limit]:
        out.append(f"### {f['nodeid']}\n{f['exc_type']}: {f['message']}\n```\n{f['longrepr'][-1500:]}\n```")
    if len(failures) > limit:
        out.append(f"...and {len(failures) - limit} more failing tests.")
    return "\n\n".join(out)


def _suspicious_block(suspicious: list[dict]) -> str:
    if not suspicious:
        return "(fault localization found no suspicious lines)"
    return "\n".join(f"- {s['file']}:{s['line']} score={s['score']} (failing tests hit {s['failed_hits']}, "
                     f"passing tests hit {s['passed_hits']})  `{s['code']}`" for s in suspicious)


def _context_block(context: list[dict]) -> str:
    return "\n\n".join(f"#### {c['file']} :: {c['symbol']}  ({c['reason']})\n```python\n{c['code']}\n```"
                       for c in context)


def _history_block(attempts: list[dict]) -> str:
    if not attempts:
        return "(this is the first attempt)"
    out = []
    for a in attempts:
        out.append(f"- Attempt {a['number']}: {a['outcome']}. Reflection: {a.get('reflection', '')}")
    return "\n".join(out)


def hypothesize(failures, suspicious, context) -> str:
    return f"""Failing tests:
{_failures_block(failures)}

Most suspicious lines (Ochiai fault localization):
{_suspicious_block(suspicious)}

Relevant code (line numbers on the left):
{_context_block(context)}

List the 2 or 3 most likely root causes, most likely first. For each give:
- "cause": one sentence, specific (name the function and the line)
- "evidence": what in the error or code supports it
- "location": "file:line"
Return a JSON list of objects with keys cause, evidence, location."""


def diagnose(failures, suspicious, context, hypotheses, origin: dict | None = None) -> str:
    def _h(i, h):
        line = f"{i + 1}. {h.get('cause')} (at {h.get('location')})"
        if h.get("verdict"):
            line += f" - probe verdict: {h['verdict']}"
        return line
    hyp = "\n".join(_h(i, h) for i, h in enumerate(hypotheses)) or "(none)"
    return f"""Failing tests:
{_failures_block(failures, limit=10)}

Most suspicious lines (Ochiai fault localization):
{_suspicious_block(suspicious)}

Root-cause hypotheses:
{hyp}
{_origin_block(origin)}
Relevant code (line numbers on the left are NOT part of the file):
{_context_block(context)}

Do NOT fix anything yet. Report the distinct bugs in the SOURCE code that make these tests fail.
Several tests can fail because of one bug; one bug per root cause.
For each bug give:
- "title": a short name, e.g. "Off-by-one in bulk_discount threshold"
- "file": path of the source file (never a test file), as shown above
- "line": the line number of the faulty code
- "cause": one or two sentences: what is wrong and why it makes the tests fail
- "tests": the failing test ids this bug explains
Return a JSON list of objects with keys title, file, line, cause, tests."""


def fix(failures, suspicious, context, hypotheses, attempts, reviewer_note: str = "", origin: dict | None = None) -> str:
    def _h(i, h):
        line = f"{i + 1}. {h.get('cause')} (at {h.get('location')}) - {h.get('evidence')}"
        if h.get("verdict"):
            line += f"\n   Probe verdict: {h['verdict'].upper()} - {h.get('why', '')}"
            if h.get("probe_output"):
                line += f"\n   Probe output: {h['probe_output'][:300]}"
        return line
    hyp = "\n".join(_h(i, h) for i, h in enumerate(hypotheses)) or "(none)"
    note = f"\nReviewer feedback on the previous fix: {reviewer_note}\n" if reviewer_note else ""
    return f"""Failing tests:
{_failures_block(failures)}

Most suspicious lines (Ochiai fault localization):
{_suspicious_block(suspicious)}

Root-cause hypotheses (most likely first, checked with probes in the sandbox):
{hyp}
{_origin_block(origin)}
Earlier attempts and why they failed (do NOT repeat them):
{_history_block(attempts)}
{note}
Relevant code (line numbers on the left are NOT part of the file):
{_context_block(context)}

Write the fix as one or more SEARCH/REPLACE blocks. SEARCH must copy the current lines exactly
(without the line-number prefix) and be unique in the file. Format:

FILE: path/to/file.py
<<<<<<< SEARCH
exact existing lines
=======
replacement lines
>>>>>>> REPLACE

Before the blocks, write one short line starting with "ROOT CAUSE:" explaining the bug."""


def reflect(diff: str, outcome: str, details: str) -> str:
    return f"""A fix attempt failed.

The patch:
```diff
{diff[-2500:] if diff else '(no diff - the patch could not be applied)'}
```

What happened: {outcome}
Details:
{details[-2500:]}

In 2 or 3 sentences: why did this attempt fail, and what should the next attempt do differently?
Be concrete. Do not write code."""


def explain(failures: list[dict], diff: str, root_cause_hint: str) -> str:
    return f"""These tests were failing:
{_failures_block(failures, limit=3)}

This patch fixed them:
```diff
{diff[-3000:]}
```
The fixer's note: {root_cause_hint}

Explain the bug for a code reviewer in plain English, in 3 sentences or fewer:
what was wrong, why it made the tests fail, and what the fix changes."""


def baseline_fix(failures, files: dict[str, str]) -> str:
    """One-shot prompt used by the evaluation baseline (no tools, no loop)."""
    code = "\n\n".join(f"#### {path}\n```python\n{src}\n```" for path, src in files.items())
    return f"""Failing tests:
{_failures_block(failures)}

Source files:
{code}

Fix the bug with SEARCH/REPLACE blocks in this format:

FILE: path/to/file.py
<<<<<<< SEARCH
exact existing lines
=======
replacement lines
>>>>>>> REPLACE"""


def _origin_block(origin: dict | None) -> str:
    if not origin or not origin.get("found"):
        return ""
    return (f"\ngit bisect found the commit that introduced the bug: {origin['short']} \"{origin['subject']}\" "
            f"({origin['author']}, {origin['date']}). Its change:\n```diff\n{origin['diff'][:2000]}\n```\n")


def probes(failures, hypotheses, context) -> str:
    hyp = "\n".join(f"{i}. {h.get('cause')} (at {h.get('location')})" for i, h in enumerate(hypotheses))
    return f"""Failing tests:
{_failures_block(failures, limit=3)}

Root-cause hypotheses (numbered from 0):
{hyp}

Relevant code:
{_context_block(context)}

For each hypothesis write a SHORT Python probe script (max 15 lines) that gathers evidence for or against it:
import the project's code (the script runs from the project root), call the suspect function with the
failing input, and print intermediate values or results. Do not modify files, do not use the network,
do not import pytest. Return a JSON list: [{{"hypothesis": 0, "code": "..."}}, ...]."""


def judge_probes(hypotheses, probe_results) -> str:
    parts = []
    for p in probe_results:
        h = hypotheses[p["hypothesis"]] if 0 <= p.get("hypothesis", -1) < len(hypotheses) else {}
        parts.append(f"Hypothesis {p.get('hypothesis')}: {h.get('cause', '')}\nProbe:\n```python\n{p['code']}\n```\n"
                     f"Output:\n```\n{p['output']}\n```")
    joined = "\n\n".join(parts)
    return f"""{joined}

For each hypothesis decide from the probe output whether it is "confirmed", "rejected" or "unclear".
Return a JSON list: [{{"hypothesis": 0, "verdict": "confirmed", "why": "one sentence"}}, ...]."""


def repro_test(failures, diff: str, explanation: str, existing_tests: list[str]) -> str:
    return f"""A bug was just fixed.

Originally failing tests:
{_failures_block(failures, limit=3)}

The fix:
```diff
{diff[-3000:]}
```
Explanation: {explanation}

Write ONE new pytest test module that pins down this exact bug so it can never come back silently.
It must FAIL on the old code and PASS on the fixed code. Test the edge case directly (e.g. the boundary
value), import from the project like the existing tests do, and use test names that start with
`test_codeguardian_` (existing test files: {existing_tests[:10]}).
Return only the Python file in a ```python block."""


def issue_test(issue: str, context_files: dict[str, str], existing_tests: dict[str, str]) -> str:
    src = "\n\n".join(f"#### {p}\n```python\n{c[:3000]}\n```" for p, c in list(context_files.items())[:6])
    tests = "\n\n".join(f"#### {p}\n```python\n{c[:1500]}\n```" for p, c in list(existing_tests.items())[:2])
    return f"""A user reported this bug, but no test fails yet:

\"\"\"{issue}\"\"\"

Project source:
{src}

Existing tests (for style and imports):
{tests or '(none)'}

Write ONE pytest test module that reproduces the reported bug: it must FAIL on the current code because of
the bug. Use test names starting with `test_issue_`. Return only the Python file in a ```python block."""
