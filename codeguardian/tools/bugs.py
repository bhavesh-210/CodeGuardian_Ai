"""Turn failing tests into a list of distinct bugs, each pinned to a file and line.

The agent shows this list to the user before it changes any code (scan first, fix
on approval). The model proposes the grouping and the cause; this module checks
every claim against the repository and the evidence, and falls back to a
deterministic grouping (by the deepest source frame in each traceback) when the
model's answer is missing or wrong.
"""
from __future__ import annotations

from pathlib import Path

from .inspector import is_test_file


def _source_frame(repo: Path, failure: dict) -> tuple[str, int] | None:
    """Deepest traceback frame inside the project's own (non-test) source."""
    root = repo.resolve()
    for fr in reversed(failure.get("frames") or []):
        path = Path(fr.get("path", ""))
        full = (root / path).resolve() if not path.is_absolute() else path.resolve()
        try:
            rel = str(full.relative_to(root))
        except ValueError:
            continue
        if full.is_file() and rel.endswith(".py") and not is_test_file(rel):
            return rel, int(fr.get("lineno") or 0)
    return None


def _line_text(repo: Path, rel: str, line: int) -> str:
    try:
        lines = (repo / rel).read_text(errors="replace").splitlines()
    except OSError:
        return ""
    return lines[line - 1].strip() if 1 <= line <= len(lines) else ""


def _function_at(repo: Path, rel: str, line: int) -> str:
    """Name of the innermost def/class that contains `line` (cheap AST walk)."""
    import ast
    try:
        tree = ast.parse((repo / rel).read_text(errors="replace"))
    except (OSError, SyntaxError, ValueError):
        return ""
    best, best_span = "", None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            end = getattr(node, "end_lineno", node.lineno)
            if node.lineno <= line <= end and (best_span is None or end - node.lineno < best_span):
                best, best_span = node.name, end - node.lineno
    return best


def _evidence(repo, rel, line, tests, failures, suspicious, hypotheses, origin) -> tuple[list[str], str]:
    ev, confidence = [], "likely"
    in_trace = [f["nodeid"] for f in failures if f["nodeid"] in tests and _source_frame(repo, f) == (rel, line)]
    if in_trace:
        ev.append(f"The traceback of {len(in_trace)} failing test{'s' if len(in_trace) != 1 else ''} ends on this line")
        confidence = "confirmed"
    for rank, s in enumerate(suspicious, 1):
        if s["file"] == rel and abs(int(s["line"]) - line) <= 3:
            ev.append(f"Fault localization ranks {rel}:{s['line']} #{rank} (Ochiai {s['score']}): run by "
                      f"{s['failed_hits']} failing and {s['passed_hits']} passing tests")
            break
    for h in hypotheses:
        loc = str(h.get("location", ""))
        if loc.split(":")[0] == rel and h.get("verdict") == "confirmed":
            ev.append(f"A sandbox probe confirmed: {h.get('cause', '')}")
            confidence = "confirmed"
            break
    if origin and origin.get("found") and rel in (origin.get("diff") or ""):
        ev.append(f"Introduced in commit {origin['short']} \"{origin['subject']}\" ({origin['date']})")
    return ev, confidence


def _make_bug(repo, rel, line, tests, failures, suspicious, hypotheses, origin, title="", cause="") -> dict:
    fails = [f for f in failures if f["nodeid"] in tests]
    first = fails[0] if fails else {}
    err = f"{first.get('exc_type', '')}: {first.get('message', '')}".strip(": ")
    ev, confidence = _evidence(repo, rel, line, tests, failures, suspicious, hypotheses, origin)
    function = _function_at(repo, rel, line)
    return {
        "title": title or (f"{first.get('exc_type') or 'Wrong result'} in {function or rel}"),
        "file": rel, "line": line, "function": function, "code": _line_text(repo, rel, line),
        "cause": cause, "error": err[:300], "tests": list(tests), "evidence": ev, "confidence": confidence,
    }


def fallback_bugs(repo: Path, failures: list[dict], suspicious: list[dict], hypotheses=(), origin=None,
                  per_test: dict | None = None) -> list[dict]:
    """Group tests by the function they crash in; a test that fails on an assertion in the test
    itself goes to its own most suspicious line (per-test Ochiai), else the overall top line."""
    per_test = per_test or {}
    groups: dict[tuple[str, str], dict] = {}
    top = next(((s["file"], int(s["line"])) for s in suspicious if not is_test_file(s["file"])), None)
    for f in failures:
        own = per_test.get(f["nodeid"])
        loc = _source_frame(repo, f) or ((own["file"], int(own["line"])) if own else None) or top
        if loc is None:
            continue
        key = (loc[0], _function_at(repo, *loc) or str(loc[1]))
        g = groups.setdefault(key, {"loc": loc, "tests": []})
        g["tests"].append(f["nodeid"])
    bugs = []
    for g in groups.values():
        (rel, line), tests = g["loc"], g["tests"]
        cause = next((h.get("cause", "") for h in hypotheses if str(h.get("location", "")).split(":")[0] == rel), "")
        bugs.append(_make_bug(repo, rel, line, tests, failures, suspicious, list(hypotheses), origin, cause=cause))
    return bugs


def build_bug_list(repo: Path, proposed, failures: list[dict], suspicious: list[dict],
                   hypotheses: list[dict], origin: dict | None, per_test: dict | None = None) -> list[dict]:
    """Validate the model's bug list; anything unverifiable is dropped or rebuilt."""
    targets = [f["nodeid"] for f in failures]
    bugs, covered = [], set()
    for b in proposed if isinstance(proposed, list) else []:
        if not isinstance(b, dict):
            continue
        rel = str(b.get("file", "")).strip().lstrip("./")
        if not rel or is_test_file(rel) or not (repo / rel).is_file():
            continue
        try:
            line = int(b.get("line") or 0)
        except (TypeError, ValueError):
            line = 0
        n_lines = len((repo / rel).read_text(errors="replace").splitlines())
        if not 1 <= line <= n_lines:
            continue
        tests = [t for t in b.get("tests") or [] if t in targets and t not in covered]
        if not tests:
            continue
        covered.update(tests)
        bugs.append(_make_bug(repo, rel, line, tests, failures, suspicious, hypotheses, origin,
                              title=str(b.get("title", ""))[:120], cause=str(b.get("cause", ""))[:400]))
    left = [f for f in failures if f["nodeid"] not in covered]
    if left:
        extra = fallback_bugs(repo, left, suspicious, hypotheses, origin, per_test)
        for e in extra:   # merge into an existing bug at the same place
            same = next((b for b in bugs if (b["file"], b["line"]) == (e["file"], e["line"])), None)
            if same:
                same["tests"] += [t for t in e["tests"] if t not in same["tests"]]
            else:
                bugs.append(e)
    located = {t for b in bugs for t in b["tests"]}
    unlocated = [f for f in failures if f["nodeid"] not in located]
    if unlocated:
        first = unlocated[0]
        bugs.append({"title": "Failing tests not traced to a source line", "file": "", "line": 0, "function": "",
                     "code": "", "cause": "Coverage and tracebacks did not point at a line in the source (for "
                                          "example, a wrong module-level value). The fixer will search for it.",
                     "error": f"{first.get('exc_type', '')}: {first.get('message', '')}".strip(": ")[:300],
                     "tests": [f["nodeid"] for f in unlocated], "evidence": [], "confidence": "unlocated"})
    for i, b in enumerate(bugs, 1):
        b["id"] = i
    return bugs


def to_markdown(bugs: list[dict], unlocated: list[str] | None = None) -> str:
    out = [f"# Bugs found: {len(bugs)}\n"]
    for b in bugs:
        where = (f"{b['file']}:{b['line']}" + (f" in `{b['function']}()`" if b["function"] else "")
                 if b["file"] else "not located")
        out.append(f"## {b['id']}. {b['title']}\n")
        out.append(f"- **Where:** {where} ({b['confidence']})")
        if b["code"]:
            out.append(f"- **Line:** `{b['code']}`")
        if b["cause"]:
            out.append(f"- **Cause:** {b['cause']}")
        if b["error"]:
            out.append(f"- **Error:** `{b['error']}`")
        out.append(f"- **Failing tests ({len(b['tests'])}):** " + ", ".join(f"`{t}`" for t in b["tests"]))
        for e in b["evidence"]:
            out.append(f"  - {e}")
        out.append("")
    if unlocated:
        out.append("Tests that could not be traced to a source line: " + ", ".join(f"`{t}`" for t in unlocated))
    return "\n".join(out)
