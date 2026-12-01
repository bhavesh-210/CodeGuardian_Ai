"""Evaluation: CodeGuardian vs a one-shot LLM baseline, plus ablations.

    python eval/run_eval.py --cases eval/cases/quixbugs --limit 20
    python eval/run_eval.py --cases eval/cases/faculty --configs full baseline
    python eval/run_eval.py --cases eval/cases/quixbugs --configs full no_localize baseline
    python eval/run_eval.py --cases eval/cases/bugsinpy --configs scan full baseline     # real bugs

Every sub-folder of --cases is one project with failing tests. Results go to
eval/results/<timestamp>/ as results.csv, summary.md and fix_rate.png.

Configs
  full              - the complete agent
  no_localize       - ablation: skip Ochiai fault localization
  no_probes         - ablation: hypotheses are not checked with sandbox probes
  single_candidate  - ablation: one candidate fix per attempt (no best-of-N)
  no_reflect        - ablation: no reflection notes between attempts
  single_try        - ablation: only one attempt (no self-correction loop)
  baseline          - one LLM call with the error + source files, no tools, no loop
  scan              - find-only mode: the bug list (file, line, cause) without changing code.
                      Runs without any model too (--no-model): then it is fault localization alone.

Real-bug cases (eval/bugsinpy.py) come with a <case>.json that says where the developers
fixed the bug; for those the results also say whether CodeGuardian's bug list pointed at
the right file and line, and whether its fix touched the same file.

The regression-test and mutation steps don't change whether a bug gets fixed, so they are
off during evaluation to save free-tier calls (turn them on with --with-proof).
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import traceback
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from codeguardian import prompts  # noqa: E402
from codeguardian.agent.graph import build_graph  # noqa: E402
from codeguardian.config import settings as base_settings  # noqa: E402
from codeguardian.llm import BaseLLM, LLMError, ScriptedLLM, get_llm  # noqa: E402
from codeguardian.tools import localize as localize_tool  # noqa: E402
from codeguardian.tools.guardrails import post_test_check, pre_test_check  # noqa: E402
from codeguardian.tools.inspector import is_test_file, python_files  # noqa: E402
from codeguardian.tools.patcher import PatchError, apply_edits, diff_hash, parse_edits  # noqa: E402
from codeguardian.tools.sandbox import changed_files, create_sandbox, current_diff  # noqa: E402
from codeguardian.tools.test_runner import run_tests  # noqa: E402

FIELDS = ["case", "config", "result", "attempts", "llm_calls", "tokens", "seconds", "failing_before",
          "failing_after", "confidence", "bugs_found", "file_hit", "line_hit", "top1_file_hit", "patch_in_fix_file",
          "note"]
LINE_SLACK = 3   # a reported line counts as a hit within this many lines of a line the developers changed


def case_meta(case: Path) -> dict:
    meta = case.parent / f"{case.name}.json"
    return json.loads(meta.read_text()) if meta.exists() else {}


def localization(final: dict, meta: dict) -> dict:
    """Did the bug list point where the developers fixed the bug?"""
    fix = meta.get("fix") or {}
    bugs = [b for b in final.get("bugs") or [] if b.get("file")]
    out = {"bugs_found": len(final.get("bugs") or [])}
    if not fix:
        return out
    out["file_hit"] = any(b["file"] in fix for b in bugs)
    out["line_hit"] = any(b["file"] in fix and any(abs(b["line"] - ln) <= LINE_SLACK for ln in fix[b["file"]])
                          for b in bugs)
    out["top1_file_hit"] = bool(bugs) and bugs[0]["file"] in fix
    if final.get("candidate_files"):
        out["patch_in_fix_file"] = any(f in fix for f in final["candidate_files"])
    return out


def run_agent_case(case: Path, llm: BaseLLM, cfg, variant: str) -> dict:
    import codeguardian.agent.graph as graph_mod

    original_localize = localize_tool.localize
    original_reflect_prompt = prompts.reflect
    try:
        if variant == "no_localize":
            graph_mod.localize_tool.localize = lambda *a, **k: []
        if variant == "no_reflect":
            prompts.reflect = lambda diff, outcome, details: "Say only: 'no reflection'."
        if variant == "single_try":
            cfg = replace(cfg, max_attempts=1, hard_max_attempts=1)
        if variant == "no_probes":
            cfg = replace(cfg, probes=False)
        if variant == "single_candidate":
            cfg = replace(cfg, candidates=1)
        graph = build_graph(llm, cfg, auto_approve=True, install_deps=False, scan_only=variant == "scan")
        final = graph.invoke({"source": str(case)},
                             {"configurable": {"thread_id": f"{case.name}-{variant}"}, "recursion_limit": 100})
    finally:
        graph_mod.localize_tool.localize = original_localize
        prompts.reflect = original_reflect_prompt
    status = final.get("status")
    result = {"approved": "fixed", "fixed": "fixed", "gave_up": "not fixed", "no_tests": "error",
              "nothing_to_fix": "nothing to fix", "diagnosed": "scanned"}.get(status, status)
    return {"result": result, "attempts": final.get("attempt_no", 0), **localization(final, case_meta(case)),
            "failing_before": len((final.get("baseline") or {}).get("failed", [])),
            "failing_after": len((final.get("after") or {}).get("failed", [])) if final.get("after") else "",
            "confidence": final.get("confidence", ""), "note": (final.get("stop_reason") or "")[:150]}


def run_baseline_case(case: Path, llm: BaseLLM, cfg) -> dict:
    """One-shot: show the LLM the failures and all source files, apply its answer, test once."""
    sb = create_sandbox(str(case), cfg.workspace_root, install_deps=False, test_paths=cfg.test_paths)
    before = run_tests(sb, timeout_per_test=cfg.test_timeout, suite_timeout=cfg.suite_timeout)
    if not before.complete or (not before.failed and not before.all_green):
        return {"result": "error", "attempts": 0, "note": before.collection_error or before.run_error or "No tests ran."}
    if not before.failed:
        return {"result": "nothing to fix", "attempts": 0, "failing_before": 0}
    in_trace = {Path(fr.path).name for f in before.failures for fr in f.frames}
    candidates = sorted((p for p in python_files(sb.repo) if not is_test_file(str(p.relative_to(sb.repo)))
                         and p.stat().st_size < 40_000), key=lambda p: (p.name not in in_trace, p.stat().st_size))
    files, budget = {}, 120_000   # what fits in one free-tier request
    for p in candidates:
        text = p.read_text(errors="replace")
        if len(text) > budget:
            continue
        files[str(p.relative_to(sb.repo))] = text
        budget -= len(text)
    try:
        answer = llm.complete("baseline", prompts.SYSTEM,
                              prompts.baseline_fix([f.to_dict() for f in before.failures], files))
        apply_edits(sb.repo, parse_edits(answer))
    except (LLMError, PatchError) as e:
        return {"result": "not fixed", "attempts": 1, "failing_before": len(before.failed), "note": str(e)[:150]}
    diff = current_diff(sb)
    pre = pre_test_check(diff, changed_files(sb), [], diff_hash(diff), 10_000)
    after = run_tests(sb, timeout_per_test=cfg.test_timeout, suite_timeout=cfg.suite_timeout)
    post = post_test_check(before.successful, before.failed, after.successful, after.failed, after.collection_error, 0, 0,
                           run_error=after.run_error or ("pytest timed out." if after.timed_out else ""))
    ok = pre.ok and post.ok
    fix = case_meta(case).get("fix") or {}
    in_fix = {"patch_in_fix_file": any(f in fix for f in changed_files(sb))} if fix else {}
    return {"result": "fixed" if ok else "not fixed", "attempts": 1, "failing_before": len(before.failed),
            "failing_after": len(after.failed), **in_fix, "note": "; ".join(pre.reasons + post.reasons)[:150]}


def summarize(rows: list[dict], out: Path) -> str:
    configs = list(dict.fromkeys(r["config"] for r in rows))
    lines = ["# Evaluation results", "", "| Config | Fixed | Not fixed | Errors | Fix rate | Avg attempts (fixed) | "
             "LLM calls | Time (s) |", "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    rates = {}
    for c in configs:
        rs = [r for r in rows if r["config"] == c and r["result"] != "nothing to fix"]
        if c == "scan":
            continue
        fixed = [r for r in rs if r["result"] == "fixed"]
        errors = [r for r in rs if r["result"] == "error"]
        rate = len(fixed) / len(rs) if rs else 0
        rates[c] = rate
        avg_att = sum(int(r["attempts"] or 0) for r in fixed) / len(fixed) if fixed else 0
        calls = sum(int(r.get("llm_calls") or 0) for r in rs)
        secs = sum(float(r.get("seconds") or 0) for r in rs)
        lines.append(f"| {c} | {len(fixed)} | {len(rs) - len(fixed) - len(errors)} | {len(errors)} | {rate:.0%} | "
                     f"{avg_att:.2f} | {calls} | {secs:.0f} |")
    if all(c == "scan" for c in configs):
        lines = ["# Evaluation results"]
    real = [r for r in rows if r.get("file_hit") not in (None, "")]
    if real:
        lines += ["", "## Did it find the right place? (real bugs, against the developers' own fix)", "",
                  "| Config | Cases | Right file in bug list | Right line (±%d) | Top bug in right file | "
                  "Fix edited the right file |" % LINE_SLACK, "| --- | --- | --- | --- | --- | --- |"]
        for c in dict.fromkeys(r["config"] for r in real):
            rs = [r for r in real if r["config"] == c]
            n = len(rs)

            def pct(key, rows=rs):
                vals = [r for r in rows if r.get(key) not in (None, "")]
                return f"{sum(bool(r[key]) for r in vals)}/{len(vals)}" if vals else "-"
            lines.append(f"| {c} | {n} | {pct('file_hit')} | {pct('line_hit')} | {pct('top1_file_hit')} | "
                         f"{pct('patch_in_fix_file')} |")
    text = "\n".join(lines) + "\n"
    (out / "summary.md").write_text(text)
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig, ax = plt.subplots(figsize=(6, 3.2))
        names = list(rates)
        ax.barh(names, [rates[n] * 100 for n in names], color=["#2a6fdb" if n == "full" else "#9aa5b1" for n in names])
        ax.set_xlim(0, 100)
        ax.set_xlabel("Fix rate (%)")
        ax.invert_yaxis()
        for i, n in enumerate(names):
            ax.text(rates[n] * 100 + 1, i, f"{rates[n]:.0%}", va="center")
        ax.spines[["top", "right"]].set_visible(False)
        fig.tight_layout()
        fig.savefig(out / "fix_rate.png", dpi=150)
    except ImportError:
        pass
    return text


def main(argv=None, llm: BaseLLM | None = None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", required=True, help="folder whose sub-folders are buggy projects")
    ap.add_argument("--configs", nargs="+", default=["full", "baseline"],
                    choices=["full", "no_localize", "no_probes", "single_candidate", "no_reflect", "single_try",
                             "baseline", "scan"])
    ap.add_argument("--no-model", action="store_true", help="no LLM (only the scan config makes sense)")
    ap.add_argument("--with-proof", action="store_true", help="also run the regression-test and mutation steps")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--test-timeout", type=int, default=3, help="per-test timeout (QuixBugs has infinite loops)")
    ap.add_argument("--out", default="eval/results")
    args = ap.parse_args(argv)

    cases = sorted(p for p in Path(args.cases).iterdir() if p.is_dir() and not p.name.startswith(("_", ".")))
    if args.only:
        cases = [c for c in cases if c.name in args.only]
    if args.limit:
        cases = cases[: args.limit]
    out = Path(args.out) / time.strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    cfg = replace(base_settings, test_timeout=args.test_timeout, flaky_reruns=1, impact_samples=100,
                  workspace_root=str(out / "runs"), repro_tests=args.with_proof, mutation=args.with_proof)
    llm = llm or (ScriptedLLM({}) if args.no_model else get_llm(cfg))

    rows = []
    with open(out / "results.csv", "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        for case in cases:
            for config in args.configs:
                calls0, toks0 = llm.usage.calls, llm.usage.prompt_tokens + llm.usage.completion_tokens
                t0 = time.time()
                meta = case_meta(case)
                case_cfg = cfg
                if meta:   # real project: only its bug's test file(s) run, with a real-world timeout
                    case_cfg = replace(cfg, test_paths=" ".join(meta.get("test_paths", [])),
                                       test_timeout=max(cfg.test_timeout, 20), bisect=False)
                try:
                    row = (run_baseline_case(case, llm, case_cfg) if config == "baseline"
                           else run_agent_case(case, llm, case_cfg, config))
                except Exception as e:  # noqa: BLE001 - keep the benchmark going
                    row = {"result": "error", "note": f"{type(e).__name__}: {e}"[:150]}
                    traceback.print_exc()
                row.update({"case": case.name, "config": config, "seconds": round(time.time() - t0, 1),
                            "llm_calls": llm.usage.calls - calls0,
                            "tokens": llm.usage.prompt_tokens + llm.usage.completion_tokens - toks0})
                rows.append(row)
                writer.writerow(row)
                fh.flush()
                where = (f" file={'Y' if row.get('file_hit') else 'n'} line={'Y' if row.get('line_hit') else 'n'}"
                         if row.get("file_hit") not in (None, "") else "")
                print(f"{case.name:<32} {config:<12} {row['result']:<14} attempts={row.get('attempts', '')} "
                      f"{row['seconds']}s{where}  {row.get('note', '')[:70]}")
    print("\n" + summarize(rows, out))
    print(f"Results in {out}")
    return rows


if __name__ == "__main__":
    main()
