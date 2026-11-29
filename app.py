"""CodeGuardian dashboard.

    streamlit run app.py

Start a run, watch each step, then review the fix with its evidence before approving it.
"""
from __future__ import annotations

import re
import sys
import traceback
import uuid
from dataclasses import replace
from pathlib import Path

import pandas as pd
import streamlit as st
from langgraph.types import Command

sys.path.insert(0, str(Path(__file__).parent))

from codeguardian.agent.graph import build_graph  # noqa: E402
from codeguardian.config import settings  # noqa: E402
from codeguardian.llm import LLMError, get_llm  # noqa: E402
from codeguardian.report import source_only  # noqa: E402
from codeguardian.tools.patcher import diff_stats  # noqa: E402

EXAMPLES = Path(__file__).parent / "examples"
DEMO_PROJECT = str(EXAMPLES / "shop")

# Plain-language name and icon for every agent step
STEPS = {
    "setup": ("Prepared a safe working copy", ":material/inventory_2:"),
    "run_tests": ("Ran the tests", ":material/science:"),
    "write_issue_test": ("Turned the bug report into a failing test", ":material/edit_note:"),
    "localize": ("Located the suspicious code", ":material/my_location:"),
    "hypothesize": ("Listed possible causes", ":material/lightbulb:"),
    "investigate": ("Checked the causes with probes", ":material/search:"),
    "generate_candidates": ("Wrote candidate fixes", ":material/build:"),
    "select_candidate": ("Tested the candidates and picked one", ":material/compare_arrows:"),
    "validate_patch": ("Checked the guardrails", ":material/shield:"),
    "apply_and_test": ("Ran the full test suite", ":material/fact_check:"),
    "reflect": ("Learned from a failed attempt", ":material/replay:"),
    "impact": ("Measured what the fix changes", ":material/difference:"),
    "repro_test": ("Wrote a regression test", ":material/add_task:"),
    "test_strength": ("Checked how strong the tests are", ":material/bug_report:"),
    "report": ("Wrote the report", ":material/description:"),
    "human_review": ("Your review", ":material/person:"),
    "open_pr": ("Committed the fix", ":material/commit:"),
}
FAIL_PATTERNS = re.compile(r"^(Rejected|Checks failed|Attempt \d+ failed|Patch could not|No candidate|LLM error|"
                           r"Issue not reproduced|Regression test not kept|Collection error|Probes skipped)", re.I)

st.set_page_config(page_title="CodeGuardian", page_icon=":material/shield:", layout="wide")

ss = st.session_state
for key, default in [("events", []), ("graph", None), ("config", None), ("waiting", False), ("llm", None),
                     ("error", ""), ("autostart_demo", False), ("demo", False)]:
    ss.setdefault(key, default)


# ------------------------------------------------------------------ settings (sidebar)
with st.sidebar:
    st.header("Settings")

    st.subheader("Model")
    demo = st.toggle("Use the offline demo model", key="demo",
                     help="Replays scripted answers for the examples/shop project. No API key or internet needed.")
    providers = [("Gemini", settings.gemini_api_key, settings.gemini_model),
                 ("Groq", settings.groq_api_key, settings.groq_model),
                 ("Ollama (local)", settings.ollama_model, settings.ollama_model)]
    for name, configured, model in providers:
        if configured:
            st.markdown(f":green[:material/check_circle:] **{name}** ready  \n`{model}`")
        else:
            st.markdown(f":gray[:material/radio_button_unchecked:] {name}: not set up")
    st.caption("Set keys or OLLAMA_MODEL in the .env file, then restart the dashboard.")

    st.subheader("Repair")
    max_attempts = st.slider("Attempts before giving up", 1, 5, settings.max_attempts)
    candidates = st.slider("Candidate fixes per attempt", 1, 4, settings.candidates,
                           help="Each candidate is tested in its own copy; the best one is kept.")
    flaky_reruns = st.slider("Re-runs to detect flaky tests", 0, 5, settings.flaky_reruns)

    st.subheader("Checks")
    probes = st.toggle("Check causes with probes", value=settings.probes,
                       help="Runs a small script for each suspected cause before writing a fix.")
    bisect = st.toggle("Find the commit that added the bug", value=settings.bisect,
                       help="Uses git bisect. Needs the project's git history.")
    repro = st.toggle("Write a regression test", value=settings.repro_tests,
                      help="Kept only if it fails on the old code and passes on the fix.")
    mutation = st.toggle("Check test strength", value=settings.mutation,
                         help="Plants small bugs in the fixed lines and checks the tests catch them.")
    st.caption("Running a local model? Turn probes and test strength off and use 1 candidate to save time.")

    st.subheader("Environment")
    install = st.toggle("Install the project's requirements", value=True)
    docker_image = st.text_input("Docker image", value=settings.docker_image, placeholder="Leave empty to run locally",
                                 help="Build it with: docker build -f Dockerfile.sandbox -t codeguardian-sandbox .")

cfg = replace(settings, max_attempts=max_attempts, hard_max_attempts=max_attempts + 1, candidates=candidates,
              flaky_reruns=flaky_reruns, probes=probes, bisect=bisect, repro_tests=repro, mutation=mutation,
              docker_image=docker_image.strip())


# ------------------------------------------------------------------ helpers
def model_line() -> str:
    if demo:
        return "Model: offline demo (scripted answers for examples/shop)"
    for name, configured, model in providers:
        if configured:
            return f"Model: {name} `{model}`"
    return "Model: none set up yet"


def step_label(node: str, ev: dict) -> tuple[str, str]:
    title, icon = STEPS.get(node, (node, ":material/radio_button_checked:"))
    msg = ev["msg"]
    failed = bool(FAIL_PATTERNS.search(msg))
    if failed:
        return f":red[**{title}**]  {msg}", ":material/error:"
    return f"**{title}**  {msg}", icon


def render_event(container, node: str, ev: dict) -> None:
    label, icon = step_label(node, ev)
    expanded = node in ("investigate", "select_candidate")
    with container.expander(label, icon=icon, expanded=expanded):
        st.caption(f"Finished at {ev['t']}, step `{node}`")
        if ev.get("candidates"):
            rows = [{"Candidate": c["candidate"], "Passed guardrails": "Yes" if c["guardrails"] else "No",
                     "Failing tests fixed": c["targets_fixed"], "Tests broken": c["regressions"],
                     "Lines changed": c["lines"]} for c in ev["candidates"]]
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
            for c in ev["candidates"]:
                if c.get("note"):
                    st.markdown(f"Candidate {c['candidate']} rejected: {c['note']}")
        if ev.get("suspicious"):
            df = pd.DataFrame(ev["suspicious"])[["file", "line", "score", "code"]]
            st.dataframe(df.rename(columns={"file": "File", "line": "Line", "score": "Suspicion (Ochiai)",
                                            "code": "Code"}), hide_index=True, width="stretch")
        if ev.get("origin"):
            o = ev["origin"]
            st.markdown(f"Introduced in commit `{o['short']}` “{o['subject']}” by {o['author']} on {o['date']}.")
            st.code(o.get("diff", ""), language="diff")
        if ev.get("hypotheses"):
            for i, h in enumerate(ev["hypotheses"], 1):
                verdict = h.get("verdict")
                tag = {"confirmed": ":green-badge[Confirmed]", "rejected": ":red-badge[Rejected]",
                       "unclear": ":orange-badge[Unclear]"}.get(verdict, ":gray-badge[Not checked]")
                st.markdown(f"{tag} **{i}. {h.get('cause', '')}** `{h.get('location', '')}`  \n"
                            f"{h.get('why') or h.get('evidence', '')}")
                if h.get("probe_output"):
                    st.code(h["probe_output"], language="text")
        if ev.get("probes"):
            with st.popover("Show probe scripts"):
                for p in ev["probes"]:
                    st.caption(f"Probe for cause {p.get('hypothesis', 0) + 1}")
                    st.code(p["code"], language="python")
        if ev.get("diff") and node != "select_candidate":
            st.code(ev["diff"], language="diff")
        if ev.get("code"):
            st.code(ev["code"], language="python")
        if ev.get("reflection"):
            st.markdown(f"**What it learned:** {ev['reflection']}")
        if ev.get("flaky"):
            st.markdown("**Flaky tests left out:** " + ", ".join(f"`{k}`" for k in ev["flaky"]))
        if ev.get("impact"):
            rows = [{"Function": r.get("function"), "Inputs compared": r.get("meaningful_inputs"),
                     "Outputs changed": r.get("outputs_changed"), "Crashes fixed": r.get("crashes_fixed"),
                     "New crashes": r.get("new_crashes")} for r in ev["impact"] if r.get("status") == "ok"]
            if rows:
                st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
            for r in ev["impact"]:
                for ex in r.get("examples", [])[:3]:
                    st.caption(f"`{r['function']}` {ex['input']}: {ex['before']} → {ex['after']}")
        if ev.get("mutation"):
            m = ev["mutation"]
            df = pd.DataFrame(m["results"]).rename(columns={"file": "File", "line": "Line", "mutation": "Planted bug",
                                                            "killed": "Caught by tests"})
            st.dataframe(df, hide_index=True, width="stretch")


def stream(payload, timeline) -> None:
    interrupted = False
    for chunk in ss.graph.stream(payload, ss.config, stream_mode="updates"):
        for node, update in chunk.items():
            if node == "__interrupt__":
                interrupted = True
                continue
            for ev in (update or {}).get("log", []):
                ss.events.append((node, ev))
                render_event(timeline, node, ev)
    ss.waiting = interrupted


def start_run(source: str, issue: str, use_demo: bool, timeline) -> None:
    ss.events, ss.waiting, ss.error, ss.graph = [], False, "", None
    src = source.strip()
    if not src:
        ss.error = "Enter a project folder or a GitHub URL first."
        return
    if not src.startswith(("http://", "https://", "git@")) and not Path(src).expanduser().is_dir():
        ss.error = f"Folder not found: {src}. Check the path, or try the offline demo."
        return
    try:
        if use_demo:
            from codeguardian.demo import make_demo_llm
            ss.llm = make_demo_llm()
        else:
            ss.llm = get_llm(cfg)
    except LLMError:
        ss.error = ("No model is set up. Add GEMINI_API_KEY, GROQ_API_KEY or OLLAMA_MODEL to the .env file and "
                    "restart the dashboard, or try the offline demo.")
        return
    ss.graph = build_graph(ss.llm, cfg, install_deps=install)
    ss.config = {"configurable": {"thread_id": uuid.uuid4().hex}, "recursion_limit": 100}
    payload = {"source": str(Path(src).expanduser()) if not src.startswith(("http", "git@")) else src}
    if issue.strip():
        payload["issue"] = issue.strip()
    with st.spinner("The agent is working. Each step appears below as it finishes."):
        try:
            stream(payload, timeline)
        except Exception as e:  # noqa: BLE001 - show the failure instead of a blank page
            ss.error = f"The run stopped with an error: {e}"
            ss.error_trace = traceback.format_exc()


def evidence(state: dict) -> list[tuple[str, str]]:
    """(status, sentence) for each proof behind the fix: pass, warn or info."""
    items = []
    base, after = state.get("baseline") or {}, state.get("after") or {}
    if after:
        items.append(("pass" if not after.get("failed") else "fail",
                      f"All {len(after.get('passed', []))} tests pass; {len(base.get('failed', []))} were failing "
                      "before."))
    lines = sum(diff_stats(source_only(state.get("candidate_diff", ""))))
    items.append(("pass", f"Guardrails passed: no test edits, no regressions, {lines} lines changed."))
    hyps = state.get("hypotheses") or []
    if any(h.get("verdict") == "confirmed" for h in hyps):
        items.append(("pass", "A probe in the sandbox confirmed the cause before the fix was written."))
    elif hyps:
        items.append(("info", "The cause was not confirmed by a probe."))
    imp = [i for i in state.get("impact") or [] if i.get("status") == "ok"]
    if imp:
        changed = sum(i["outputs_changed"] for i in imp)
        seen = sum(i["previously_ok"] for i in imp)
        fixed = sum(i["crashes_fixed"] for i in imp)
        new = sum(i["new_crashes"] for i in imp)
        items.append(("pass" if new == 0 else "fail",
                      f"Impact: output changed on {changed} of {seen} inputs that worked before, "
                      f"{fixed} crashes fixed, {new} new crashes."))
    repro = state.get("repro") or {}
    if repro.get("status") == "added":
        items.append(("pass", f"Added a regression test that fails on the old code: `{repro['path']}`."))
    elif repro:
        items.append(("info", f"No regression test added: {repro.get('reason', '')}"))
    mut = state.get("mutation") or {}
    if mut.get("total"):
        items.append(("pass" if mut["score"] >= 0.5 else "warn",
                      f"Tests caught {mut['killed']} of {mut['total']} bugs planted in the fixed lines."))
    origin = state.get("origin") or {}
    if origin.get("found"):
        items.append(("info", f"Bug introduced in commit `{origin['short']}` “{origin['subject']}”."))
    return items


ICON = {"pass": ":green[:material/check_circle:]", "fail": ":red[:material/cancel:]",
        "warn": ":orange[:material/warning:]", "info": ":gray[:material/info:]"}
VERDICT = {
    "fixed": (":blue-badge[:material/rate_review: Fix ready for your review]", "info"),
    "approved": (":green-badge[:material/check: Approved and committed]", "success"),
    "rejected": (":gray-badge[:material/close: Rejected]", "info"),
    "gave_up": (":red-badge[:material/error: Could not fix]", "error"),
    "nothing_to_fix": (":gray-badge[:material/done_all: Nothing to fix]", "info"),
    "running": (":blue-badge[:material/pending: Working]", "info"),
}


def demote_headings(md: str) -> str:
    """The report is shown inside the page: keep its headings smaller than the page's."""
    return re.sub(r"^(#{1,3}) ", lambda m: "#" * (len(m.group(1)) + 3) + " ", md, flags=re.M)


# ------------------------------------------------------------------ page
st.title("CodeGuardian")
st.markdown("Finds the bug behind failing tests, fixes it, and proves the fix before you approve it.")

with st.container(border=True):
    c1, c2 = st.columns([5, 1.3], vertical_alignment="bottom")
    source = c1.text_input("Project folder or GitHub URL", value=DEMO_PROJECT,
                           placeholder="/path/to/project or https://github.com/you/repo")
    start = c2.button("Fix this project", type="primary", icon=":material/play_arrow:", width="stretch",
                      disabled=ss.waiting)
    with st.expander("Describe a bug (optional)", icon=":material/edit_note:"):
        issue = st.text_area("Bug report", label_visibility="collapsed", height=90,
                             placeholder="Example: slugify('Hello  World') returns 'hello--world' with a double hyphen.")
        st.caption("If no test fails yet, the agent first writes a test that reproduces this bug.")
    st.caption(model_line() + ("  \nFinish the review below before starting a new run." if ss.waiting else ""))

left, right = st.columns([3, 2], gap="large")
timeline_heading = left.empty()
timeline = left.container()

if start or ss.autostart_demo:
    use_demo = demo or ss.autostart_demo
    src = DEMO_PROJECT if ss.autostart_demo else source
    ss.autostart_demo = False
    timeline_heading.subheader("What the agent did")
    start_run(src, issue, use_demo, timeline)
    if not ss.events:
        timeline_heading.empty()
elif ss.events:
    timeline_heading.subheader("What the agent did")
    for node, ev in ss.events:
        render_event(timeline, node, ev)

if ss.error:
    with left:
        st.error(ss.error, icon=":material/error:")
        if "offline demo" in ss.error:
            if st.button("Try the offline demo", icon=":material/play_circle:"):
                ss.autostart_demo, ss.error = True, ""
                st.rerun()
        if ss.get("error_trace"):
            with st.expander("Technical details"):
                st.code(ss.error_trace, language="text")
            ss.error_trace = ""

# ------------------------------------------------------------------ empty state
if ss.graph is None and not ss.error:
    with left:
        st.subheader("How it works")
        st.markdown(
            "1. Runs your tests and finds the ones that fail.\n"
            "2. Locates the bug and checks its guesses with small probe scripts.\n"
            "3. Writes candidate fixes, tests each one, and rejects any that edit tests or break others.\n"
            "4. Proves the fix (impact, regression test, test strength) and waits for your approval.")
        st.caption("No model set up yet? The offline demo runs the full pipeline on a small shop project.")
        if st.button("Try the offline demo", icon=":material/play_circle:"):
            ss.autostart_demo = True
            st.rerun()

# ------------------------------------------------------------------ verdict + review
if ss.graph is not None:
    state = ss.graph.get_state(ss.config).values
    status = state.get("status", "running")
    with right:
        st.subheader("Verdict")
        badge, _ = VERDICT.get(status, (status, "info"))
        st.markdown(badge)
        base, after = state.get("baseline") or {}, state.get("after") or {}
        m1, m2, m3 = st.columns(3)
        m1.metric("Failing before", len(base.get("failed", [])))
        m2.metric("Failing after", len(after.get("failed", [])) if after else "–")
        m3.metric("Attempts", state.get("attempt_no", 0))
        if state.get("confidence") and state["confidence"] != "none":
            st.markdown(f"**Confidence: {state['confidence']}**")

        if status in ("fixed", "approved", "rejected"):
            st.markdown("**Why you can trust this fix**")
            for kind, text in evidence(state):
                st.markdown(f"{ICON[kind]} {text}")
        elif status in ("gave_up", "nothing_to_fix"):
            st.markdown(f"**Why it stopped:** {state.get('stop_reason', '')}")

        if state.get("explanation") and status in ("fixed", "approved", "rejected"):
            st.markdown("**Root cause**")
            st.markdown(state["explanation"])
        if state.get("candidate_diff") and status in ("fixed", "approved", "rejected"):
            with st.expander("The change", icon=":material/difference:", expanded=ss.waiting):
                st.code(state["candidate_diff"], language="diff")

        if ss.waiting:
            with st.container(border=True):
                st.markdown("**Your review**  \nApprove to commit this fix on its own branch. Nothing is pushed.")
                b1, b2 = st.columns(2)
                decision = None
                if b1.button("Approve and commit", type="primary", icon=":material/check:", width="stretch"):
                    decision = {"decision": "approve"}
                if b2.button("Reject", icon=":material/close:", width="stretch"):
                    decision = {"decision": "reject"}
                note = st.text_input("Or tell the agent what to change", placeholder="Example: keep the old function name")
                if st.button("Send back with this note", icon=":material/replay:", disabled=not note.strip(),
                             width="stretch"):
                    decision = {"decision": "retry", "note": note.strip()}
                if decision:
                    with st.spinner("Continuing..."):
                        stream(Command(resume=decision), timeline)
                    st.rerun()

        if state.get("pr"):
            pr = state["pr"]
            if pr.get("url"):
                st.success(f"Pull request opened: {pr['url']}", icon=":material/check_circle:")
            else:
                st.success(f"Committed `{pr.get('commit', '')[:8]}` on branch `{pr.get('branch')}`.",
                           icon=":material/check_circle:")
                if pr.get("error"):
                    st.caption(pr["error"])
                patch = Path(pr.get("patch", ""))
                if patch.exists():
                    st.download_button("Download the patch", patch.read_text(), file_name=patch.name,
                                       icon=":material/download:")

        if state.get("report"):
            c1, c2 = st.columns(2)
            c1.download_button("Download the report", state["report"], file_name="REPORT.md",
                               icon=":material/download:", width="stretch")
            if ss.llm:
                u = ss.llm.usage
                tokens = u.prompt_tokens + u.completion_tokens
                c2.caption(f"{u.calls} model calls" + (f", {tokens:,} tokens" if tokens else ""))
            with st.expander("Full report", icon=":material/description:"):
                st.markdown(demote_headings(state["report"]))
