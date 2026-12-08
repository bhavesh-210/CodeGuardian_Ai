"""Command line entry point.

    codeguardian path/or/github-url [--auto-approve] [--no-install]
    codeguardian examples/issue_demo --issue-file examples/issue_demo/ISSUE.md
    codeguardian examples/shop --candidates 3 --docker codeguardian-sandbox
"""
from __future__ import annotations

import argparse
import sys
import uuid
from dataclasses import replace
from pathlib import Path

from langgraph.types import Command

from .agent.graph import build_graph
from .config import Settings, settings
from .llm import LLMError, ScriptedLLM, get_llm


def print_event(node: str, update: dict) -> None:
    for ev in (update or {}).get("log", []):
        print(f"[{ev['t']}] {node:<15} {ev['msg']}")
        if ev.get("diff") and node == "generate_fix":
            print("\n".join("      " + line for line in ev["diff"].splitlines()[:40]))


def run_agent(source: str, llm, auto_approve: bool = False, install_deps: bool = True, interactive: bool = True,
              issue: str = "", cfg: Settings | None = None, *, test_only: bool = False,
              scan_only: bool = False) -> dict:
    graph = build_graph(llm, cfg or settings, auto_approve=auto_approve, install_deps=install_deps,
                        test_only=test_only, scan_only=scan_only)
    config = {"configurable": {"thread_id": uuid.uuid4().hex}, "recursion_limit": 100}
    payload = {"source": source}
    if issue:
        payload["issue"] = issue
    while True:
        interrupted = None
        for chunk in graph.stream(payload, config, stream_mode="updates"):
            for node, update in chunk.items():
                if node == "__interrupt__":
                    interrupted = update[0].value
                else:
                    print_event(node, update)
        if not interrupted:
            break
        state = graph.get_state(config).values
        if interrupted.get("kind") == "bugs":
            payload = Command(resume=_ask_bugs(interrupted["bugs"], interactive))
            continue
        print("\n" + "=" * 70)
        print(state.get("report", ""))
        print("=" * 70)
        if not interactive:
            payload = Command(resume={"decision": "reject", "note": ""})
            continue
        ans = (_prompt("Approve this fix and open a PR? [y = approve / n = reject / r = retry with a note]: ") or "n").strip().lower()
        if ans.startswith("y"):
            payload = Command(resume={"decision": "approve"})
        elif ans.startswith("r"):
            payload = Command(resume={"decision": "retry", "note": _prompt("Note for the agent: ") or ""})
        else:
            payload = Command(resume={"decision": "reject"})
    return graph.get_state(config).values


def _prompt(question: str) -> str | None:
    """Ask on stdin. Returns None when there is no one to answer (stdin closed or piped empty)."""
    try:
        return input(question)
    except EOFError:
        print("\nNo input available (stdin is closed). Run in a terminal, or use --auto-approve for unattended runs.")
        return None


def print_bugs(bugs: list[dict]) -> None:
    print("\n" + "=" * 70)
    print(f"Found {len(bugs)} bug{'s' if len(bugs) != 1 else ''}. No code has been changed yet.\n")
    for b in bugs:
        where = (f"{b['file']}:{b['line']}" + (f" in {b['function']}()" if b["function"] else "")
                 if b["file"] else "not located yet")
        print(f"  [{b['id']}] {b['title']}")
        print(f"      where : {where}   ({b['confidence']})")
        if b["code"]:
            print(f"      line  : {b['code']}")
        if b["cause"]:
            print(f"      cause : {b['cause']}")
        print(f"      tests : {len(b['tests'])} failing ({', '.join(t.split('::')[-1] for t in b['tests'][:4])})")
    print("=" * 70)


def _ask_bugs(bugs: list[dict], interactive: bool) -> dict:
    print_bugs(bugs)
    if not interactive:
        return {"decision": "stop"}
    raw = _prompt("Fix them? [a = all / numbers like 1,3 / n = stop here]: ")
    if raw is None:
        return {"decision": "stop"}
    ans = raw.strip().lower()
    if ans in ("", "a", "all", "y", "yes"):
        return {"decision": "fix", "bugs": [b["id"] for b in bugs]}
    ids = [int(x) for x in ans.replace(" ", ",").split(",") if x.isdigit()]
    valid = [i for i in ids if any(b["id"] == i for b in bugs)]
    return {"decision": "fix", "bugs": valid} if valid else {"decision": "stop"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="CodeGuardian AI - autonomous Python debugging agent")
    ap.add_argument("source", help="local project folder or GitHub URL")
    ap.add_argument("--auto-approve", action="store_true", help="skip the human approval step")
    ap.add_argument("--test-only", action="store_true", help="run the test suite without a model or repairs")
    ap.add_argument("--scan", action="store_true", help="find and explain the bugs, but do not change any code")
    ap.add_argument("--no-install", action="store_true", help="do not install the project's Python dependencies")
    ap.add_argument("--issue", default="", help="bug report text; used to write a failing test when none fails yet")
    ap.add_argument("--issue-file", help="read the bug report from a file")
    ap.add_argument("--candidates", type=int, help="candidate fixes per attempt (best-of-N)")
    ap.add_argument("--tests", help="only run these test paths, e.g. \"tests/unit tests/test_api.py\"")
    ap.add_argument("--docker", metavar="IMAGE", help="run project code in this Docker image (see Dockerfile.sandbox)")
    ap.add_argument("--demo", action="store_true", help="offline scripted LLM (only for examples/shop)")
    ap.add_argument("--fast", action="store_true", help="skip probes, mutation testing and the regression test "
                                                        "(fewer LLM calls on the free tier)")
    args = ap.parse_args(argv)
    cfg = settings
    if args.candidates:
        cfg = replace(cfg, candidates=args.candidates)
    if args.docker:
        cfg = replace(cfg, docker_image=args.docker)
    if args.tests:
        cfg = replace(cfg, test_paths=args.tests)
    if args.fast:
        cfg = replace(cfg, probes=False, mutation=False, repro_tests=False, candidates=1)
    issue = args.issue
    if args.test_only:
        issue = ""
    elif args.issue_file:
        issue = Path(args.issue_file).read_text()
    try:
        if args.test_only:
            llm = ScriptedLLM({})
        elif args.demo:
            from .demo import make_demo_llm
            llm = make_demo_llm()
        else:
            llm = get_llm(cfg)
    except LLMError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    final = run_agent(args.source, llm, args.auto_approve, not args.no_install, issue=issue, cfg=cfg,
                      test_only=args.test_only, scan_only=args.scan)
    if args.scan and final.get("bugs"):
        print_bugs(final["bugs"])
    status = final.get("status")
    print(f"\nStatus: {status}   Report: {final.get('report_path')}")
    if final.get("stop_reason") and (status == "error" or (args.test_only and status in ("gave_up", "no_tests"))):
        print(final["stop_reason"], file=sys.stderr)
    if final.get("pr"):
        print(f"PR / patch: {final['pr']}")
    if args.test_only:
        if status == "tests_passed":
            return 0
        if status == "no_tests":
            return 5
        exit_code = (final.get("baseline") or {}).get("exit_code")
        return exit_code if exit_code in (1, 2, 3, 4, 5) else 1
    return 0 if status in ("fixed", "approved", "nothing_to_fix", "diagnosed") else 1


if __name__ == "__main__":
    sys.exit(main())
