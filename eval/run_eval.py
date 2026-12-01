"""Evaluation: CodeGuardian vs a one-shot LLM baseline, plus ablations.

    python eval/run_eval.py --cases eval/cases/quixbugs --limit 20
    python eval/run_eval.py --cases eval/cases/faculty --configs full baseline
    python eval/run_eval.py --cases eval/cases/quixbugs --configs full no_localize baseline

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

The regression-test and mutation steps don't change whether a bug gets fixed, so they are
off during evaluation to save free-tier calls (turn them on with --with-proof).
"""
from __future__ import annotations

import argparse
import csv
import sys
import time
import traceback
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from codeguardian import prompts  # noqa: E402
from codeguardian.agent.graph import build_graph  # noqa: E402
from codeguardian.config import settings as base_settings  # noqa: E402
from codeguardian.llm import BaseLLM, LLMError, get_llm  # noqa: E402
from codeguardian.tools import localize as localize_tool  # noqa: E402
from codeguardian.tools.guardrails import post_test_check, pre_test_check  # noqa: E402
from codeguardian.tools.inspector import is_test_file, python_files  # noqa: E402
from codeguardian.tools.patcher import PatchError, apply_edits, diff_hash, parse_edits  # noqa: E402
from codeguardian.tools.sandbox import changed_files, create_sandbox, current_diff  # noqa: E402
from codeguardian.tools.test_runner import run_tests  # noqa: E402

FIELDS = ["case", "config", "result", "attempts", "llm_calls", "tokens", "seconds", "failing_before",
          "failing_after", "confidence", "note"]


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
        graph = build_graph(llm, cfg, auto_approve=True, install_deps=False)
        final = graph.invoke({"source": str(case)},
                             {"configurable": {"thread_id": f"{case.name}-{variant}"}, "recursion_limit": 100})
    finally:
        graph_mod.localize_tool.localize = original_localize
        prompts.reflect = original_reflect_prompt
    status = final.get("status")
    result = {"approved": "fixed", "fixed": "fixed", "gave_up": "not fixed", "no_tests": "error",
              "nothing_to_fix": "nothing to fix"}.get(status, status)
    return {"result": result, "attempts": final.get("attempt_no", 0),
            "failing_before": len((final.get("baseline") or {}).get("failed", [])),
            "failing_after": len((final.get("after") or {}).get("failed", [])) if final.get("after") else "",
            "confidence": final.get("confidence", ""), "note": (final.get("stop_reason") or "")[:150]}


def run_baseline_case(case: Path, llm: BaseLLM, cfg) -> dict:
    """One-shot: show the LLM the failures and all source files, apply its answer, test once."""
    sb = create_sandbox(str(case), cfg.workspace_root, install_deps=False)
    before = run_tests(sb, timeout_per_test=cfg.test_timeout, suite_timeout=cfg.suite_timeout)
    if not before.complete or (not before.failed and not before.all_green):
        return {"result": "error", "attempts": 0, "note": before.collection_error or before.run_error or "No tests ran."}
    if not before.failed:
        return {"result": "nothing to fix", "attempts": 0, "failing_before": 0}
    files = {str(p.relative_to(sb.repo)): p.read_text() for p in python_files(sb.repo)
             if not is_test_file(str(p.relative_to(sb.repo))) and p.stat().st_size < 40_000}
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
    return {"result": "fixed" if ok else "not fixed", "attempts": 1, "failing_before": len(before.failed),
            "failing_after": len(after.failed), "note": "; ".join(pre.reasons + post.reasons)[:150]}


def summarize(rows: list[dict], out: Path) -> str:
    configs = list(dict.fromkeys(r["config"] for r in rows))
    lines = ["# Evaluation results", "", "| Config | Fixed | Not fixed | Errors | Fix rate | Avg attempts (fixed) | "
             "LLM calls | Time (s) |", "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    rates = {}
    for c in configs:
        rs = [r for r in rows if r["config"] == c and r["result"] != "nothing to fix"]
        fixed = [r for r in rs if r["result"] == "fixed"]
        errors = [r for r in rs if r["result"] == "error"]
        rate = len(fixed) / len(rs) if rs else 0
        rates[c] = rate
        avg_att = sum(int(r["attempts"] or 0) for r in fixed) / len(fixed) if fixed else 0
        calls = sum(int(r.get("llm_calls") or 0) for r in rs)
        secs = sum(float(r.get("seconds") or 0) for r in rs)
        lines.append(f"| {c} | {len(fixed)} | {len(rs) - len(fixed) - len(errors)} | {len(errors)} | {rate:.0%} | "
                     f"{avg_att:.2f} | {calls} | {secs:.0f} |")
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
                             "baseline"])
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
    llm = llm or get_llm(cfg)

    rows = []
    with open(out / "results.csv", "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        for case in cases:
            for config in args.configs:
                calls0, toks0 = llm.usage.calls, llm.usage.prompt_tokens + llm.usage.completion_tokens
                t0 = time.time()
                try:
                    row = run_baseline_case(case, llm, cfg) if config == "baseline" else run_agent_case(case, llm, cfg, config)
                except Exception as e:  # noqa: BLE001 - keep the benchmark going
                    row = {"result": "error", "note": f"{type(e).__name__}: {e}"[:150]}
                    traceback.print_exc()
                row.update({"case": case.name, "config": config, "seconds": round(time.time() - t0, 1),
                            "llm_calls": llm.usage.calls - calls0,
                            "tokens": llm.usage.prompt_tokens + llm.usage.completion_tokens - toks0})
                rows.append(row)
                writer.writerow(row)
                fh.flush()
                print(f"{case.name:<32} {config:<12} {row['result']:<14} attempts={row.get('attempts', '')} "
                      f"{row['seconds']}s  {row.get('note', '')[:70]}")
    print("\n" + summarize(rows, out))
    print(f"Results in {out}")
    return rows


if __name__ == "__main__":
    main()
