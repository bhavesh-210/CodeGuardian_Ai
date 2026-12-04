"""The CodeGuardian agent as a LangGraph state graph.

setup -> run_tests --(no failing test + issue text)--> write_issue_test -> run_tests
      -> localize (Ochiai + git bisect) -> hypothesize -> investigate (sandbox probes)
      -> generate_candidates ==Send==> evaluate_candidate x N (parallel, git worktrees)
      -> select_candidate -> validate_patch -> apply_and_test
           --(pass)--> impact -> repro_test -> test_strength -> report -> human_review -> open_pr
           --(fail)--> reflect --(budget left)--> hypothesize
                               --(budget used / stuck)--> report
"""
from __future__ import annotations

import time

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send, interrupt

from .. import prompts
from ..config import Settings, settings as default_settings
from ..llm import BaseLLM, LLMError
from ..report import build_report, score_confidence
from ..tools import bugs as bugs_tool
from ..tools import flaky as flaky_tool
from ..tools import github_pr, impact as impact_tool, localize as localize_tool
from ..tools import mutation as mutation_tool, origin as origin_tool, probe as probe_tool, repro as repro_tool
from ..tools.guardrails import literals_from_tests, new_failures, post_test_check, pre_test_check
from ..tools.inspector import is_test_file, python_files, select_context
from ..tools.patcher import PatchError, apply_edits, diff_hash, diff_stats, parse_edits
from ..tools.sandbox import (Sandbox, SandboxSetupError, add_worktree, changed_files, create_sandbox, current_diff, diff_since,
                             files_since, remove_worktree, reset_to_clean)
from ..tools.selection import focus_tests, is_large
from ..tools.static_checks import ruff_error_count
from ..tools.test_runner import Failure, Frame, TestResult, run_tests
from .state import AgentState


def _sb(state: dict) -> Sandbox:
    return Sandbox.from_dict(state["sandbox"])


def _ev(node: str, msg: str, **data) -> dict:
    return {"node": node, "msg": msg, "t": time.strftime("%H:%M:%S"), **data}


def _failures(state: AgentState) -> list[Failure]:
    return [Failure(**{**f, "frames": [Frame(**fr) for fr in f.get("frames", [])]}) for f in state.get("failures", [])]


def _protected(state: dict) -> list[str]:
    """Tests that must not break: originally passing + any fixed by a kept checkpoint."""
    flaky = set(state.get("flaky", {}))
    base = state.get("protected") or TestResult.from_dict(state.get("baseline") or {}).successful
    return [t for t in base if t not in flaky]


def _ignored(state: dict) -> dict:
    """Failing tests the repair must not judge: flaky ones and bugs the user chose not to fix."""
    return {**state.get("flaky", {}), **{t: 0.0 for t in state.get("deferred", [])}}


def _all_tests(state: dict) -> list[str]:
    base = TestResult.from_dict(state.get("baseline") or {})
    return [*base.passed, *base.failed, *base.skipped, *base.xfailed, *base.xpassed]


def _hint(answer: str) -> str:
    return next((ln.split(":", 1)[1].strip() for ln in answer.splitlines()
                 if ln.strip().upper().startswith("ROOT CAUSE:")), "")


def _fail(outcome: str, details: str, failing_after: int = -1, signatures=None) -> dict:
    return {"pending_outcome": outcome, "pending_details": details, "pending_failing_after": failing_after,
            "pending_signatures": signatures or [], "pending_targets_ok": False}


def _budget(cfg, checkpoints: int) -> int:
    # every kept partial fix earns one more attempt, up to twice the normal budget
    return min(cfg.max_attempts + checkpoints, cfg.max_attempts * 2)


def _post_check(state: AgentState, res: TestResult, ruff_before: int = 0, ruff_after: int = 0):
    return post_test_check(_protected(state), state["targets"], res.successful, res.failed,
                           res.collection_error, ruff_before, ruff_after,
                           run_error=res.run_error or ("pytest timed out." if res.timed_out else ""),
                           flaky=_ignored(state))


def build_graph(llm: BaseLLM, cfg: Settings | None = None, auto_approve: bool = False,
                install_deps: bool = True, checkpointer=None, *, test_only: bool = False,
                scan_only: bool = False):
    cfg = cfg or default_settings

    # ================================================================ intake
    def setup(state: AgentState) -> dict:
        try:
            sb = create_sandbox(state["source"], cfg.workspace_root, install_deps=install_deps,
                                docker_image=cfg.docker_image, test_paths=cfg.test_paths)
        except SandboxSetupError as exc:
            return {"sandbox": exc.sandbox.to_dict(), "status": "error", "stop_reason": str(exc),
                    "log": [_ev("setup", str(exc).splitlines()[0])]}
        where = f" in Docker ({cfg.docker_image})" if cfg.docker_image else ""
        return {"sandbox": sb.to_dict(), "attempts": [], "attempt_no": 0, "warnings": [], "status": "running",
                "tried_hashes": [], "candidates": ["__reset__"], "checkpoints": [],
                "start_sha": sb.git("rev-parse", "HEAD").stdout.strip(),
                "log": [_ev("setup", f"Working copy ready on branch {sb.branch}{where}", path=str(sb.repo))]}

    def run_tests_node(state: AgentState) -> dict:
        sb = _sb(state)
        res = run_tests(sb, timeout_per_test=cfg.test_timeout, suite_timeout=cfg.suite_timeout)
        log = [_ev("run_tests", res.counts(), passed=len(res.passed), failed=len(res.failed))]
        if res.collection_error:
            return {"baseline": res.to_dict(), "status": "gave_up", "targets": [],
                    "stop_reason": "Tests could not be collected (import error, missing dependency or syntax error):\n"
                                   + res.collection_error[-1500:],
                    "log": log + [_ev("run_tests", "Collection error - cannot continue")]}
        if not res.complete:
            details = f"\n{res.raw_tail}" if res.raw_tail else ""
            return {"baseline": res.to_dict(), "status": "gave_up", "targets": [],
                    "stop_reason": f"{res.run_error or 'The test run was interrupted.'}{details}",
                    "log": log + [_ev("run_tests", res.run_error or "Test run interrupted")]}
        if test_only and (res.failed or res.all_green):
            return {"baseline": res.to_dict(), "status": "tests_failed" if res.failed else "tests_passed",
                    "targets": res.failed, "stop_reason": res.counts() + ".", "log": log}
        # a test that hangs until the timeout is a deterministic bug (e.g. an infinite loop): no need to re-run it
        hung = {f.nodeid for f in res.failures if "Timeout" in f.message or "Timeout" in f.exc_type}
        rerun = [t for t in res.failed if t not in hung]
        # on a big suite, re-run only the failing tests' files to look for flakiness
        scope = sorted({t.split("::", 1)[0] for t in rerun}) if is_large(res.total, cfg.focus_threshold) else None
        flaky = flaky_tool.detect_flaky(sb, rerun, cfg.flaky_reruns, cfg.test_timeout, cfg.suite_timeout, nodeids=scope)
        if flaky:
            log.append(_ev("run_tests", f"Flaky tests found, left out of the repair: {list(flaky)}", flaky=flaky))
        targets = [t for t in res.failed if t not in flaky]
        failures = [f.to_dict() for f in res.failures if f.nodeid in targets]
        if not targets:
            if not test_only and state.get("issue") and not state.get("issue_test"):
                return {"baseline": res.to_dict(), "flaky": flaky, "targets": [], "failures": [],
                        "log": log + [_ev("run_tests", "No failing test yet; writing one from the issue text")]}
            if res.failed:
                reason, status = "Only flaky tests fail. No deterministic failure to repair.", "nothing_to_fix"
            elif not res.all_green:
                reason = "No tests were collected." if not res.total else "No tests ran to a passing or failing outcome."
                status = "no_tests"
            else:
                reason = "All tests pass." if len(res.passed) == res.total else res.counts() + "."
                status = "nothing_to_fix"
            return {"baseline": res.to_dict(), "flaky": flaky, "targets": [], "failures": [],
                    "status": status, "stop_reason": reason, "log": log + [_ev("run_tests", reason)]}
        return {"baseline": res.to_dict(), "flaky": flaky, "targets": targets, "failures": failures,
                "protected": res.successful, "log": log}

    def write_issue_test(state: AgentState) -> dict:
        sb = _sb(state)
        sources = {str(p.relative_to(sb.repo)): p.read_text() for p in python_files(sb.repo)
                   if not is_test_file(str(p.relative_to(sb.repo))) and p.stat().st_size < 30_000}
        tests = {str(p.relative_to(sb.repo)): p.read_text() for p in python_files(sb.repo)
                 if is_test_file(str(p.relative_to(sb.repo))) and p.name != "conftest.py"}
        base = TestResult.from_dict(state["baseline"])
        try:
            answer = llm.complete("issue_test", prompts.SYSTEM, prompts.issue_test(state["issue"], sources, tests))
            result = repro_tool.add_issue_test(sb, repro_tool.extract_test_code(answer),
                                               f"test_issue_{sb.run_id}.py", cfg.test_timeout, cfg.suite_timeout,
                                               preferred_tests=base.successful + base.skipped + base.xfailed)
        except LLMError as e:
            result = {"status": "rejected", "reason": f"LLM error: {e}"}
        if result["status"] != "added":
            return {"issue_test": result, "status": "nothing_to_fix",
                    "stop_reason": f"Could not reproduce the issue with a failing test: {result['reason']}",
                    "log": [_ev("write_issue_test", f"Issue not reproduced: {result['reason']}")]}
        return {"issue_test": result,
                "log": [_ev("write_issue_test", f"Added {result['path']}, which fails as the issue describes",
                            code=result["code"])]}

    # ================================================================ diagnosis
    def localize_node(state: AgentState) -> dict:
        sb = _sb(state)
        base = state["baseline"]
        found = localize_tool.localize_full(sb, state["targets"], base["passed"], cfg.top_suspicious,
                                            cfg.test_timeout, cfg.suite_timeout)
        suspicious = found["suspicious"]
        context = select_context(sb.repo, _failures(state), suspicious)
        top = ", ".join(f"{s['file']}:{s['line']} ({s['score']})" for s in suspicious[:3]) or "none"
        log = [_ev("localize", f"Top suspicious lines: {top}", suspicious=suspicious[:5], snippets=len(context))]
        origin = state.get("origin")
        if cfg.bisect and origin is None:
            origin = origin_tool.find_origin(sb, state["targets"][0], timeout_per_run=max(30, cfg.test_timeout * 3))
            if origin and origin.get("found"):
                log.append(_ev("localize", f"git bisect: bug introduced in {origin['short']} \"{origin['subject']}\" "
                                           f"({origin['date']})", origin=origin))
            elif origin:
                log.append(_ev("localize", f"git bisect: {origin['reason'][:120]}"))
        return {"suspicious": suspicious, "per_test": found["per_test"], "context": context,
                "origin": origin if origin is not None else {}, "log": log}

    def hypothesize(state: AgentState) -> dict:
        try:
            hyps = llm.complete_json("hypothesize", prompts.SYSTEM,
                                     prompts.hypothesize(state["failures"], state["suspicious"], state["context"]))
            hyps = [h for h in hyps if isinstance(h, dict)][:3] if isinstance(hyps, list) else []
        except LLMError as e:
            return {"hypotheses": [], "log": [_ev("hypothesize", f"No hypotheses ({str(e)[:100]})")]}
        return {"hypotheses": hyps,
                "log": [_ev("hypothesize", f"{len(hyps)} hypotheses; top: {hyps[0].get('cause', '') if hyps else '-'}",
                            hypotheses=hyps)]}

    def investigate(state: AgentState) -> dict:
        hyps = state.get("hypotheses", [])
        if not cfg.probes or not hyps:
            return {}
        sb = _sb(state)
        try:
            plan = llm.complete_json("probe", prompts.SYSTEM, prompts.probes(state["failures"], hyps, state["context"]))
            plan = [p for p in plan if isinstance(p, dict) and "code" in p] if isinstance(plan, list) else []
            results = probe_tool.run_probes(sb, plan, timeout=max(10, cfg.test_timeout))
            verdicts = llm.complete_json("judge", prompts.SYSTEM, prompts.judge_probes(hyps, results)) if results else []
        except LLMError as e:
            return {"log": [_ev("investigate", f"Probes skipped ({str(e)[:100]})")]}
        hyps = [dict(h) for h in hyps]
        for v in verdicts if isinstance(verdicts, list) else []:
            i = v.get("hypothesis")
            if isinstance(i, int) and 0 <= i < len(hyps):
                hyps[i]["verdict"] = str(v.get("verdict", "unclear")).lower()
                hyps[i]["why"] = v.get("why", "")
        for r in results:
            i = r.get("hypothesis")
            if isinstance(i, int) and 0 <= i < len(hyps):
                hyps[i]["probe_output"] = r["output"][:600]
        order = {"confirmed": 0, "unclear": 1, None: 1, "rejected": 2}
        hyps.sort(key=lambda h: order.get(h.get("verdict"), 1))
        summary = ", ".join(f"#{i + 1} {h.get('verdict', 'unclear')}" for i, h in enumerate(hyps))
        return {"hypotheses": hyps, "probes": results,
                "log": [_ev("investigate", f"Ran {len(results)} probe{'s' if len(results) != 1 else ''}: {summary}", hypotheses=hyps, probes=results)]}

    # ================================================================ scan: report bugs before changing code
    def diagnose(state: AgentState) -> dict:
        sb = _sb(state)
        try:
            proposed = llm.complete_json("diagnose", prompts.SYSTEM, prompts.diagnose(
                state["failures"], state["suspicious"], state["context"], state.get("hypotheses", []),
                state.get("origin")))
        except LLMError:
            proposed = []
        bugs = bugs_tool.build_bug_list(sb.repo, proposed, state["failures"], state["suspicious"],
                                        state.get("hypotheses", []), state.get("origin"), state.get("per_test", {}))
        path = sb.root / "BUGS.md"
        path.write_text(bugs_tool.to_markdown(bugs))
        where = "; ".join(f"{b['file']}:{b['line']}" if b["file"] else "one not located" for b in bugs[:4])
        return {"bugs": bugs, "bugs_path": str(path), "scan_done": True,
                "log": [_ev("diagnose", f"Found {len(bugs)} bug{'s' if len(bugs) != 1 else ''}: {where}",
                            bugs=bugs)]}

    def choose_bugs(state: AgentState) -> dict:
        bugs = state.get("bugs", [])
        if scan_only or not bugs:
            why = ("Scan only: no code was changed." if bugs else
                   "No bug could be traced to a source line, so nothing was changed.")
            return {"status": "diagnosed", "stop_reason": why, "log": [_ev("choose_bugs", why)]}
        if auto_approve or not cfg.scan_first:
            decision = {"decision": "fix", "bugs": [b["id"] for b in bugs]}
        else:
            decision = interrupt({"kind": "bugs", "question": f"Found {len(bugs)} bug(s). Which should I fix?",
                                  "bugs": bugs, "bugs_path": state.get("bugs_path", "")})
            if isinstance(decision, str):
                decision = {"decision": decision}
        if decision.get("decision") != "fix":
            why = "Stopped after the scan. No code was changed."
            return {"status": "diagnosed", "stop_reason": why, "log": [_ev("choose_bugs", why)]}
        ids = set(decision.get("bugs") or [b["id"] for b in bugs])
        chosen = [b for b in bugs if b["id"] in ids] or bugs
        tests = {t for b in chosen for t in b["tests"]}
        targets = [t for t in state["targets"] if t in tests]
        deferred = [t for t in state["targets"] if t not in tests]
        names = ", ".join(f"#{b['id']}" for b in chosen)
        return {"targets": targets, "deferred": deferred,
                "failures": [f for f in state["failures"] if f["nodeid"] in tests],
                "log": [_ev("choose_bugs", f"Fixing bug {names} ({len(targets)} failing test"
                                           f"{'s' if len(targets) != 1 else ''})", chosen=sorted(ids))]}

    # ================================================================ repair (best-of-N)
    def generate_candidates(state: AgentState) -> dict:
        n = state.get("attempt_no", 0) + 1
        k = max(1, cfg.candidates)
        user = prompts.fix(state["failures"], state["suspicious"], state["context"], state.get("hypotheses", []),
                           state.get("attempts", []), state.get("reviewer_note", ""), state.get("origin"))
        answers, errors = [], []
        for i in range(k):
            temperature = (0.2 if n == 1 else 0.5) if i == 0 else min(1.0, 0.6 + 0.2 * i)
            try:
                answers.append(llm.complete("fix", prompts.SYSTEM, user, temperature))
            except LLMError as e:
                errors.append(str(e))
        out = {"candidate_answers": answers, "candidates": ["__reset__"], "candidate_diff": "",
               "log": [_ev("generate_candidates", f"Attempt {n}: wrote {len(answers)} candidate fix{'es' if len(answers) != 1 else ''}")]}
        if not answers:
            out.update(_fail("LLM call failed", "\n".join(errors)))
        return out

    def fan_out(state: AgentState):
        answers = state.get("candidate_answers", [])
        if not answers:
            return "reflect"
        seen = [a.get("diff_hash", "") for a in state.get("attempts", [])] + state.get("tried_hashes", [])
        common = {"sandbox": state["sandbox"], "targets": state["targets"], "attempt": state.get("attempt_no", 0) + 1,
                  "baseline_passed": _protected(state), "flaky": _ignored(state),
                  "seen": seen, "all_tests": _all_tests(state)}
        return [Send("evaluate_candidate", {**common, "index": i, "answer": a}) for i, a in enumerate(answers)]

    def evaluate_candidate(payload: dict) -> dict:
        """Runs once per candidate, in parallel, each in its own git worktree."""
        sb = Sandbox.from_dict(payload["sandbox"])
        i, answer = payload["index"], payload["answer"]
        result = {"index": i, "answer": answer, "diff": "", "hash": "", "files": [], "applied": False,
                  "pre_ok": False, "reasons": [], "targets_passed": 0, "regressions": 0, "complete": False}
        wt = add_worktree(sb, f"a{payload['attempt']}_c{i}")
        try:
            try:
                apply_edits(wt, parse_edits(answer))
            except PatchError as e:
                result["reasons"] = [f"Patch could not be applied: {e}"]
                return {"candidates": [result]}
            diff = current_diff(sb, cwd=wt)
            files = changed_files(sb, cwd=wt)
            h = diff_hash(diff)
            pre = pre_test_check(diff, files, payload["seen"], h, cfg.max_diff_lines)
            result.update({"diff": diff, "hash": h, "files": files, "applied": True, "pre_ok": pre.ok,
                           "reasons": list(pre.reasons)})
            if not pre.ok:
                return {"candidates": [result]}
            # on a big suite, screen candidates with the related tests only (the chosen one gets the full run)
            all_tests = payload.get("all_tests", [])
            focus = (focus_tests(wt, all_tests, payload["targets"], files)
                     if is_large(len(all_tests), cfg.focus_threshold) else [])
            res = run_tests(sb, nodeids=focus or None, timeout_per_test=cfg.test_timeout,
                            suite_timeout=cfg.suite_timeout, cwd=wt)
            passed = set(res.successful)
            in_scope = [t for t in payload["baseline_passed"] if not focus or t.split("::", 1)[0] in focus]
            unexpected = new_failures(res.failed, payload["baseline_passed"], payload["targets"], payload["flaky"])
            result.update({"targets_passed": sum(t in passed for t in payload["targets"]),
                           "regressions": len(unexpected) + sum(t not in passed for t in in_scope),
                           "complete": res.complete, "focused": len(focus)})
            if res.collection_error:
                result["reasons"].append("tests could not be collected")
            elif not res.complete:
                result["reasons"].append(res.run_error or "test run interrupted")
            return {"candidates": [result]}
        finally:
            remove_worktree(sb, wt)

    def select_candidate(state: AgentState) -> dict:
        sb = _sb(state)
        cands = sorted(state.get("candidates", []), key=lambda c: c["index"])
        n_targets = len(state["targets"])

        def score(c):
            a, r = diff_stats(c["diff"])
            green = c["complete"] and c["targets_passed"] == n_targets and c["regressions"] == 0
            return (c["applied"], c["pre_ok"], green, c["complete"], c["targets_passed"] - c["regressions"], -(a + r))

        tried = state.get("tried_hashes", []) + [c["hash"] for c in cands if c["hash"]]
        table = [{"candidate": c["index"] + 1, "applied": c["applied"], "guardrails": c["pre_ok"],
                  "targets_fixed": f"{c['targets_passed']}/{n_targets}", "regressions": c["regressions"],
                  "lines": sum(diff_stats(c["diff"])), "note": "; ".join(c["reasons"])[:120]} for c in cands]
        if not cands or not any(c["applied"] for c in cands):
            reasons = "\n".join(r for c in cands for r in c["reasons"]) or "no candidates"
            return {**_fail("Patch could not be applied", reasons), "tried_hashes": tried, "candidate_diff": "",
                    "log": [_ev("select_candidate", "No candidate could be applied", candidates=table)]}
        best = max(cands, key=score)
        try:
            apply_edits(sb.repo, parse_edits(best["answer"]))
        except PatchError as e:  # should not happen: it applied in the worktree
            reset_to_clean(sb)
            return {**_fail("Patch could not be applied", str(e)), "tried_hashes": tried, "candidate_diff": ""}
        diff = current_diff(sb)
        return {"candidate_diff": diff, "candidate_hash": diff_hash(diff), "candidate_files": changed_files(sb),
                "root_cause_hint": _hint(best["answer"]), "pending_outcome": "", "pending_targets_ok": False,
                "tried_hashes": [h for h in tried if h != best["hash"]],
                "candidate_table": {"picked": best["index"] + 1, "rows": table},
                "log": [_ev("select_candidate", f"Picked candidate {best['index'] + 1} of {len(cands)}: it fixed "
                                                f"{best['targets_passed']} of {n_targets} failing tests in its own copy"
                                                + (f" (screened with {best['focused']} related test files; the full "
                                                   "suite runs next)" if best.get("focused") else ""),
                            candidates=table, diff=diff)]}

    def validate_patch(state: AgentState) -> dict:
        sb = _sb(state)
        seen = [a.get("diff_hash", "") for a in state.get("attempts", [])] + state.get("tried_hashes", [])
        v = pre_test_check(state["candidate_diff"], state["candidate_files"], seen, state["candidate_hash"],
                           cfg.max_diff_lines, literals_from_tests(sb.baseline, state["targets"]))
        out = {"warnings": state.get("warnings", []) + v.warnings}
        if not v.ok:
            out.update(_fail("Rejected by guardrails", "\n".join(v.reasons)))
            out["log"] = [_ev("validate_patch", "Rejected: " + "; ".join(v.reasons))]
        else:
            out["log"] = [_ev("validate_patch", "Guardrails passed" + (f" ({len(v.warnings)} warning)" if v.warnings else ""))]
        return out

    def apply_and_test(state: AgentState) -> dict:
        sb = _sb(state)
        res = run_tests(sb, timeout_per_test=cfg.test_timeout, suite_timeout=cfg.suite_timeout)
        files = state["candidate_files"]
        r_before, r_after = ruff_error_count(sb.baseline, files), ruff_error_count(sb.repo, files)
        v = _post_check(state, res, r_before, r_after)
        msg = res.counts()
        if v.ok:
            return {"after": res.to_dict(), "pending_outcome": "",
                    "log": [_ev("apply_and_test", f"All checks pass ({msg})", passed=len(res.passed), failed=len(res.failed))]}
        details = "\n".join(v.reasons)
        if res.failures:
            f0 = res.failures[0]
            details += f"\nFirst failure: {f0.nodeid}\n{f0.exc_type}: {f0.message}\n{f0.longrepr[-1200:]}"
        elif res.collection_error:
            details += "\n" + res.collection_error[-1200:]
        elif not res.complete and res.raw_tail:
            details += "\n" + res.raw_tail[-1200:]
        out = _fail(v.reasons[0][:160], details, len(res.failed) if res.complete else -1,
                    [f.signature for f in res.failures])
        passed = set(res.successful)
        out["pending_targets_ok"] = res.complete and all(t in passed for t in state["targets"])
        fixed_now = [t for t in state["targets"] if t in passed]
        only_targets_left = all(r.startswith(tuple("0123456789")) and "target test" in r for r in v.reasons)
        if fixed_now and only_targets_left and res.complete:
            # partial progress with nothing broken: keep it instead of throwing it away
            left = [t for t in state["targets"] if t not in passed]
            out["pending_partial"] = {"fixed": fixed_now, "left": left,
                                      "failures": [f.to_dict() for f in res.failures if f.nodeid in left]}
            out["log"] = [_ev("apply_and_test", f"Partial progress ({msg}): fixed {len(fixed_now)} of "
                                                f"{len(state['targets'])} failing tests, nothing broken",
                              passed=len(res.passed), failed=len(res.failed))]
            return out
        out["pending_partial"] = {}
        out["log"] = [_ev("apply_and_test", f"Checks failed ({msg}): {v.reasons[0][:120]}",
                          passed=len(res.passed), failed=len(res.failed))]
        return out

    def checkpoint(state: AgentState) -> dict:
        """Keep a fix that turned some failing tests green without breaking anything; continue on the rest."""
        sb = _sb(state)
        part = state["pending_partial"]
        n = state.get("attempt_no", 0) + 1
        total = len(part["fixed"]) + len(part["left"])
        sb.git("add", "-A")
        sb.git("reset", "-q", "--", ".codeguardian")
        sb.git("commit", "-q", "-m", f"CodeGuardian: partial fix ({len(part['fixed'])} of {total} failing tests)")
        attempt = {"number": n, "diff": state.get("candidate_diff", ""), "diff_hash": state.get("candidate_hash", ""),
                   "outcome": f"Partial fix kept: fixed {len(part['fixed'])} of {total} failing tests",
                   "details": "Still failing: " + ", ".join(part["left"]), "reflection": "",
                   "failing_after": len(part["left"]), "signatures": [], "targets_ok": False}
        checkpoints = state.get("checkpoints", []) + [{"attempt": n, "fixed": part["fixed"]}]
        out = {"attempts": state.get("attempts", []) + [attempt], "attempt_no": n, "checkpoints": checkpoints,
               "targets": part["left"], "failures": part["failures"],
               "protected": _protected(state) + part["fixed"], "pending_partial": {}, "pending_outcome": "",
               "candidate_diff": "", "hypotheses": [],
               "log": [_ev("checkpoint", f"Kept the partial fix ({len(part['fixed'])} tests now pass). "
                                         f"Next: the {len(part['left'])} still failing",
                           fixed=part["fixed"], left=part["left"])]}
        if n >= _budget(cfg, len(checkpoints)):
            out.update({"status": "gave_up",
                        "stop_reason": f"Out of attempts. Kept {len(checkpoints)} partial fix(es), but "
                                       f"{len(part['left'])} test(s) still fail: {part['left'][:5]}"})
        return out

    def reflect(state: AgentState) -> dict:
        sb = _sb(state)
        n = state.get("attempt_no", 0) + 1
        try:
            reflection = llm.complete("reflect", prompts.SYSTEM,
                                      prompts.reflect(state.get("candidate_diff", ""), state["pending_outcome"],
                                                      state.get("pending_details", ""))).strip()
        except LLMError:
            reflection = state["pending_outcome"]
        attempt = {"number": n, "diff": state.get("candidate_diff", ""), "diff_hash": state.get("candidate_hash", "")
                   if state.get("candidate_diff") else "",
                   "outcome": state["pending_outcome"], "details": state.get("pending_details", "")[:1500],
                   "reflection": reflection[:800], "failing_after": state.get("pending_failing_after", -1),
                   "signatures": state.get("pending_signatures", []),
                   "targets_ok": state.get("pending_targets_ok", False)}
        reset_to_clean(sb)
        attempts = state.get("attempts", []) + [attempt]

        # adaptive budget
        stop_reason = ""
        allowed = _budget(cfg, len(state.get("checkpoints", [])))
        if attempt["failing_after"] != -1 and attempt["failing_after"] < len(state["targets"]):
            allowed = max(allowed, cfg.hard_max_attempts)  # making progress: allow one extra try
        sigs = [tuple(sorted(a.get("signatures", []))) for a in attempts if a.get("signatures")]
        if attempt["outcome"] == "LLM call failed":
            # no model answered (rate limit, timeout, no connection): more attempts would fail the same way
            stop_reason = ("No AI model answered (free-tier limit, timeout or no connection), so no fix was "
                           "written and your code is unchanged. Wait a minute and try again, or add a fallback "
                           "model (GROQ_API_KEY, or start Ollama). Details: " + attempt["details"][:300])
        elif len(sigs) >= 2 and sigs[-1] == sigs[-2] and len(attempts) >= 2 and attempts[-2].get("signatures"):
            stop_reason = "The same error appeared twice in a row; the agent is stuck."
        elif n >= allowed:
            stop_reason = f"Used all {n} attempts without a fix that passes every check."
        if stop_reason and any(a.get("targets_ok") and "Regression" in a.get("outcome", "") for a in attempts):
            stop_reason += (" At least one attempt made the failing tests pass but broke tests that passed "
                            "before, so the tests may contradict each other. A human should check the spec.")
        out = {"attempts": attempts, "attempt_no": n, "candidate_diff": "",
               "log": [_ev("reflect", f"Attempt {n} failed: {attempt['outcome'][:100]}", reflection=reflection)]}
        if stop_reason:
            out.update({"status": "gave_up", "stop_reason": stop_reason})
        return out

    # ================================================================ proof
    def impact(state: AgentState) -> dict:
        sb = _sb(state)
        start = state.get("start_sha", "")
        full_diff = diff_since(sb, start) if start else state["candidate_diff"]
        full_files = files_since(sb, start) if start else state["candidate_files"]
        res = impact_tool.analyze(sb, full_files, cfg.impact_samples)
        n = state.get("attempt_no", 0) + 1
        attempt = {"number": n, "diff": state["candidate_diff"], "diff_hash": state["candidate_hash"],
                   "outcome": "passed all checks", "reflection": "",
                   "failing_after": len(state["after"]["failed"]), "signatures": []}
        summary = "; ".join(f"{r['function']}() changed {r['outputs_changed']} of {r['previously_ok']} working outputs, "
                            f"fixed {r['crashes_fixed']} crashes, added {r['new_crashes']} new"
                            for r in res if r["status"] == "ok") or "no comparable functions"
        return {"impact": res, "status": "fixed", "attempts": state.get("attempts", []) + [attempt], "attempt_no": n,
                "candidate_diff": full_diff, "candidate_files": full_files,
                "log": [_ev("impact", summary, impact=res)]}

    def repro_test(state: AgentState) -> dict:
        if not cfg.repro_tests:
            return {}
        sb = _sb(state)
        existing = [str(p.relative_to(sb.repo)) for p in python_files(sb.repo) if is_test_file(str(p.relative_to(sb.repo)))]
        try:
            answer = llm.complete("repro", prompts.SYSTEM,
                                  prompts.repro_test(state["failures"], state["candidate_diff"],
                                                     state.get("root_cause_hint", ""), existing))
            result = repro_tool.verify_repro(sb, repro_tool.extract_test_code(answer),
                                             f"test_codeguardian_{sb.run_id}.py", cfg.test_timeout, cfg.suite_timeout,
                                             preferred_tests=state["targets"])
        except LLMError as e:
            result = {"status": "rejected", "reason": f"LLM error: {e}"}
        if result["status"] == "added":
            suite = run_tests(sb, timeout_per_test=cfg.test_timeout, suite_timeout=cfg.suite_timeout)
            verdict = _post_check(state, suite)
            if verdict.ok and set(result["tests"]).issubset(suite.passed):
                start = state.get("start_sha", "")
                return {"repro": result, "after": suite.to_dict(),
                        "candidate_diff": diff_since(sb, start) if start else current_diff(sb),
                        "candidate_files": files_since(sb, start) if start else changed_files(sb),
                        "log": [_ev("repro_test", f"Added regression test {result['path']}: fails on the old code "
                                    f"and passes in the fixed suite ({suite.counts()})", code=result["code"])]}
            (sb.repo / result["path"]).unlink(missing_ok=True)
            reason = "; ".join(verdict.reasons) or "the generated tests did not all pass in the full suite"
            result = {"status": "rejected", "reason": reason}
        return {"repro": result, "log": [_ev("repro_test", f"Regression test not kept: {result['reason']}")]}

    def test_strength(state: AgentState) -> dict:
        if not cfg.mutation:
            return {}
        sb = _sb(state)
        # mutants are only made in source files (test files in the diff, like a new regression test, are skipped)
        all_tests = _all_tests(state)
        focus = (focus_tests(sb.repo, all_tests, state["targets"], state.get("candidate_files", []))
                 if is_large(len(all_tests), cfg.focus_threshold) else None)
        res = mutation_tool.mutation_check(sb, state["candidate_diff"], cfg.max_mutants, cfg.test_timeout,
                                           cfg.suite_timeout, flaky=_ignored(state), nodeids=focus)
        if not res["total"]:
            message = ("Mutation check could not complete for any mutant" if res["inconclusive"]
                       else "No mutants could be made from the changed lines")
            return {"mutation": res, "log": [_ev("test_strength", message)]}
        return {"mutation": res,
                "log": [_ev("test_strength", f"Tests caught {res['killed']} of {res['total']} bugs planted in the fixed lines",
                            mutation=res)]}

    # ================================================================ hand-off
    def report(state: AgentState) -> dict:
        sb = _sb(state)
        explanation = ""
        if state.get("status") == "fixed":
            try:
                explanation = llm.complete("explain", prompts.SYSTEM,
                                           prompts.explain(state["failures"], state["candidate_diff"],
                                                           state.get("root_cause_hint", ""))).strip()
            except LLMError:
                explanation = state.get("root_cause_hint", "")
        conf, reasons = score_confidence(state) if state.get("status") == "fixed" else ("none", [])
        text = build_report({**state, "explanation": explanation, "confidence": conf,
                             "confidence_reasons": reasons}, llm.usage.to_dict())
        path = sb.root / "REPORT.md"
        path.write_text(text)
        return {"explanation": explanation, "confidence": conf, "confidence_reasons": reasons,
                "report": text, "report_path": str(path),
                "log": [_ev("report", f"Report written ({state.get('status')}, confidence {conf})", path=str(path),
                            usage=llm.usage.to_dict())]}

    def human_review(state: AgentState) -> dict:
        if auto_approve:
            decision = {"decision": "approve", "note": "auto-approved"}
        else:
            decision = interrupt({"question": "Approve this fix?", "diff": state["candidate_diff"],
                                  "report_path": state.get("report_path", ""), "confidence": state.get("confidence")})
            if isinstance(decision, str):
                decision = {"decision": decision, "note": ""}
        d = decision.get("decision", "reject")
        out = {"review": decision, "log": [_ev("human_review", f"Reviewer decision: {d}", note=decision.get("note", ""))]}
        if d == "approve":
            out["status"] = "approved"
        elif d == "retry" and decision.get("note"):
            reset_to_clean(_sb(state))
            out.update({"status": "running", "reviewer_note": decision["note"], "after": {}, "repro": {}, "mutation": {}})
        else:
            out["status"] = "rejected"
        return out

    def open_pr(state: AgentState) -> dict:
        sb = _sb(state)
        title = "CodeGuardian: fix " + ", ".join(t.split("::")[-1] for t in state["targets"][:3])
        commit_sha = github_pr.commit_fix(sb, title)
        patch = github_pr.export_patch(sb, sb.root, state.get("start_sha", ""))
        pr = {"commit": commit_sha, "patch": str(patch), "branch": sb.branch}
        if sb.source.startswith(("http", "git@")):
            pr.update(github_pr.open_pull_request(sb, title, state.get("report", ""), cfg.github_token))
        msg = f"PR opened: {pr['url']}" if pr.get("url") else f"Committed {commit_sha[:8]} on {sb.branch}; patch at {patch.name}"
        if pr.get("error"):
            msg += f" ({pr['error']})"
        return {"pr": pr, "log": [_ev("open_pr", msg)]}

    # ================================================================ routing
    def after_tests(state: AgentState) -> str:
        if state.get("status") != "running":
            return "report"
        if state.get("targets"):
            return "localize"
        return "write_issue_test" if state.get("issue") and not state.get("issue_test") else "report"

    def after_issue(state: AgentState) -> str:
        return "run_tests" if (state.get("issue_test") or {}).get("status") == "added" else "report"

    def after_investigate(state: AgentState) -> str:
        return "generate_candidates" if state.get("scan_done") else "diagnose"

    def after_choose(state: AgentState) -> str:
        return "generate_candidates" if state.get("status") == "running" else "report"

    def after_select(state: AgentState) -> str:
        return "validate_patch" if state.get("candidate_diff") else "reflect"

    def after_validate(state: AgentState) -> str:
        return "reflect" if state.get("pending_outcome") else "apply_and_test"

    def after_apply(state: AgentState) -> str:
        if not state.get("pending_outcome"):
            return "impact"
        return "checkpoint" if state.get("pending_partial") else "reflect"

    def after_checkpoint(state: AgentState) -> str:
        return "report" if state.get("status") == "gave_up" else "localize"

    def after_reflect(state: AgentState) -> str:
        return "report" if state.get("status") == "gave_up" else "hypothesize"

    def after_report(state: AgentState) -> str:
        return "human_review" if state.get("status") == "fixed" else END

    def after_review(state: AgentState) -> str:
        s = state.get("status")
        if s == "approved":
            return "open_pr"
        if s == "running":
            return "hypothesize"
        return END

    g = StateGraph(AgentState)
    for name, fn in [("setup", setup), ("run_tests", run_tests_node), ("write_issue_test", write_issue_test),
                     ("localize", localize_node), ("hypothesize", hypothesize), ("investigate", investigate),
                     ("diagnose", diagnose), ("choose_bugs", choose_bugs),
                     ("generate_candidates", generate_candidates), ("evaluate_candidate", evaluate_candidate),
                     ("select_candidate", select_candidate), ("validate_patch", validate_patch),
                     ("apply_and_test", apply_and_test), ("checkpoint", checkpoint), ("reflect", reflect), ("impact", impact),
                     ("repro_test", repro_test), ("test_strength", test_strength), ("report", report),
                     ("human_review", human_review), ("open_pr", open_pr)]:
        g.add_node(name, fn)
    g.add_edge(START, "setup")
    g.add_conditional_edges("setup", lambda state: "run_tests" if state["status"] == "running" else "report",
                            ["run_tests", "report"])
    g.add_conditional_edges("run_tests", after_tests, ["localize", "write_issue_test", "report"])
    g.add_conditional_edges("write_issue_test", after_issue, ["run_tests", "report"])
    g.add_edge("localize", "hypothesize")
    g.add_edge("hypothesize", "investigate")
    g.add_conditional_edges("investigate", after_investigate, ["diagnose", "generate_candidates"])
    g.add_edge("diagnose", "choose_bugs")
    g.add_conditional_edges("choose_bugs", after_choose, ["generate_candidates", "report"])
    g.add_conditional_edges("generate_candidates", fan_out, ["evaluate_candidate", "reflect"])
    g.add_edge("evaluate_candidate", "select_candidate")
    g.add_conditional_edges("select_candidate", after_select, ["validate_patch", "reflect"])
    g.add_conditional_edges("validate_patch", after_validate, ["reflect", "apply_and_test"])
    g.add_conditional_edges("apply_and_test", after_apply, ["reflect", "checkpoint", "impact"])
    g.add_conditional_edges("checkpoint", after_checkpoint, ["localize", "report"])
    g.add_conditional_edges("reflect", after_reflect, ["report", "hypothesize"])
    g.add_edge("impact", "repro_test")
    g.add_edge("repro_test", "test_strength")
    g.add_edge("test_strength", "report")
    g.add_conditional_edges("report", after_report, ["human_review", END])
    g.add_conditional_edges("human_review", after_review, ["open_pr", "hypothesize", END])
    g.add_edge("open_pr", END)
    return g.compile(checkpointer=checkpointer or InMemorySaver())
