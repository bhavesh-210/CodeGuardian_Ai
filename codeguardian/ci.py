"""GitHub Action bot: when tests fail in CI, run CodeGuardian and comment the fix on the PR.

    python -m codeguardian.ci [project_dir]

Used by .github/workflows/codeguardian.yml (see examples/github-action/). It never pushes
code from CI: it posts the report and the suggested patch as a PR comment, and a human
applies it. Exit code is 0 so the bot never hides the original test failure.
"""
from __future__ import annotations

import json
import os
import sys
import uuid
from dataclasses import replace

from .agent.graph import build_graph
from .config import settings
from .llm import LLMError, get_llm

MAX_COMMENT = 60_000  # GitHub's limit is 65,536 characters


def _pr_number() -> int | None:
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path or not os.path.exists(path):
        return None
    with open(path) as fh:
        event = json.load(fh)
    return (event.get("pull_request") or {}).get("number") or event.get("number")


def build_comment(state: dict) -> str:
    status = state.get("status")
    head = {"fixed": "### 🛡️ CodeGuardian found a fix for the failing tests",
            "gave_up": "### 🛡️ CodeGuardian could not fix the failing tests",
            "nothing_to_fix": "### 🛡️ CodeGuardian: nothing to fix"}.get(status, f"### 🛡️ CodeGuardian: {status}")
    body = [head, ""]
    if status == "fixed":
        body += [f"**Confidence:** {state.get('confidence')}  ", f"**Root cause:** {state.get('explanation', '')}", "",
                 "<details><summary>Suggested patch (apply with <code>git apply</code>)</summary>", "",
                 "```diff", state.get("candidate_diff", "").strip(), "```", "</details>", ""]
    body += ["<details><summary>Full report</summary>", "", state.get("report", ""), "</details>"]
    text = "\n".join(body)
    return text if len(text) <= MAX_COMMENT else text[:MAX_COMMENT] + "\n\n_(report truncated)_"


def post_comment(text: str) -> str:
    repo_name, token, number = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN"), _pr_number()
    if not (repo_name and token and number):
        return "not a pull request run (or no GITHUB_TOKEN): comment not posted"
    from github import Github

    pr = Github(token).get_repo(repo_name).get_pull(number)
    comment = pr.create_issue_comment(text)
    return comment.html_url


def main(argv=None) -> int:
    project = (argv or sys.argv[1:] or ["."])[0]
    # no one is there to pick bugs in CI: fix all of them, the PR comment shows the bug list
    cfg = replace(settings, workspace_root=os.environ.get("CG_WORKSPACE", "/tmp/codeguardian_runs"), scan_first=False)
    try:
        llm = get_llm(cfg)
    except LLMError as e:
        print(f"CodeGuardian skipped: {e}")
        return 0
    graph = build_graph(llm, cfg, auto_approve=False, install_deps=True)
    config = {"configurable": {"thread_id": uuid.uuid4().hex}, "recursion_limit": 100}
    for chunk in graph.stream({"source": project}, config, stream_mode="updates"):
        for node, update in chunk.items():
            for ev in (update or {}).get("log", []) if node != "__interrupt__" else []:
                print(f"[{node}] {ev['msg']}")
    # the graph pauses at human_review: in CI the "human" is the PR reviewer, so we stop here
    state = graph.get_state(config).values
    comment = build_comment(state)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as fh:
            fh.write(comment + "\n")
    print("Comment:", post_comment(comment))
    if state.get("candidate_diff") and state.get("status") == "fixed":
        with open("codeguardian.patch", "w") as fh:
            fh.write(state["candidate_diff"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
