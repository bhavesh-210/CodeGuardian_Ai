"""Feature 14 - live dashboard.

    streamlit run app.py

Shows every agent step as it happens (localization, probes, candidate fixes, guardrails,
impact analysis, regression test, mutation check), and the Approve / Reject / Retry
buttons for the human review step.
"""
from __future__ import annotations

import sys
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

ICONS = {"setup": "📦", "run_tests": "🧪", "write_issue_test": "📝", "localize": "🎯", "hypothesize": "💡",
         "investigate": "🔎", "generate_candidates": "🛠️", "select_candidate": "🏁", "validate_patch": "🛡️",
         "apply_and_test": "✅", "reflect": "🔁", "impact": "🔬", "repro_test": "🧷", "test_strength": "🧬",
         "report": "📄", "human_review": "🙋", "open_pr": "🚀"}
EXAMPLES = Path(__file__).parent / "examples"

st.set_page_config(page_title="CodeGuardian AI", page_icon="🛡️", layout="wide")
st.title("🛡️ CodeGuardian AI")
st.caption("Autonomous Python debugging agent: localize → hypothesize → probe → fix → verify → prove → explain")

ss = st.session_state
ss.setdefault("events", [])
ss.setdefault("graph", None)
ss.setdefault("config", None)
ss.setdefault("waiting", False)
ss.setdefault("llm", None)

# ------------------------------------------------------------------ sidebar
with st.sidebar:
    st.header("Project")
    source = st.text_input("Folder or GitHub URL", value=str(EXAMPLES / "shop"))
    issue = st.text_area("Bug report (optional)", height=80,
                         help="If no test fails yet, the agent first writes a failing test from this text.")
    demo = st.toggle("Offline demo LLM", value=False,
                     help="Scripted answers for examples/shop only: demo without an API key or internet.")
    st.header("Agent")
    max_attempts = st.slider("Max attempts", 1, 5, settings.max_attempts)
    candidates = st.slider("Candidate fixes per attempt (best-of-N)", 1, 4, settings.candidates)
    flaky_reruns = st.slider("Flaky re-runs", 0, 5, settings.flaky_reruns)
    c1, c2 = st.columns(2)
    probes = c1.toggle("Sandbox probes", value=settings.probes)
    bisect = c2.toggle("git bisect", value=settings.bisect)
    repro = c1.toggle("Regression test", value=settings.repro_tests)
    mutation = c2.toggle("Mutation check", value=settings.mutation)
    install = st.toggle("Install project requirements", value=True)
    docker_image = st.text_input("Docker image (optional)", value=settings.docker_image,
                                 help="Build it with: docker build -f Dockerfile.sandbox -t codeguardian-sandbox .")
    cfg = replace(settings, max_attempts=max_attempts, hard_max_attempts=max_attempts + 1, candidates=candidates,
                  flaky_reruns=flaky_reruns, probes=probes, bisect=bisect, repro_tests=repro, mutation=mutation,
                  docker_image=docker_image.strip())
    st.divider()
    st.write("**LLM providers**")
    st.write(("🟢" if cfg.gemini_api_key else "⚪") + f" Gemini `{cfg.gemini_model}`")
    st.write(("🟢" if cfg.groq_api_key else "⚪") + f" Groq `{cfg.groq_model}` (fallback)")
    st.write(("🟢" if cfg.ollama_model else "⚪") + f" Ollama `{cfg.ollama_model or 'not set'}` (local)")
    start = st.button("▶ Fix this project", type="primary", width="stretch", disabled=ss.waiting)


def make_llm():
    if demo:
        from codeguardian.demo import make_demo_llm
        return make_demo_llm()
    return get_llm(cfg)


def render_event(container, node, ev):
    expanded = node in ("select_candidate", "investigate") or (node == "test_strength" and bool(ev.get("mutation")))
    with container:
        with st.expander(f"{ICONS.get(node, '•')} `{ev['t']}` **{node}**: {ev['msg']}", expanded=expanded):
            if ev.get("candidates"):
                st.dataframe(pd.DataFrame(ev["candidates"]), hide_index=True, width="stretch")
            if ev.get("diff"):
                st.code(ev["diff"], language="diff")
            if ev.get("suspicious"):
                st.dataframe(pd.DataFrame(ev["suspicious"]), hide_index=True, width="stretch")
            if ev.get("origin"):
                o = ev["origin"]
                st.markdown(f"Introduced in **`{o['short']}`** \"{o['subject']}\" by {o['author']} ({o['date']})")
                st.code(o.get("diff", ""), language="diff")
            if ev.get("hypotheses"):
                for i, h in enumerate(ev["hypotheses"], 1):
                    badge = {"confirmed": "🟢", "rejected": "🔴", "unclear": "🟡"}.get(h.get("verdict"), "⚪")
                    st.markdown(f"{badge} {i}. **{h.get('cause', '')}** `{h.get('location', '')}`  \n"
                                f"_{h.get('why') or h.get('evidence', '')}_")
                    if h.get("probe_output"):
                        st.code(h["probe_output"], language="text")
            if ev.get("probes"):
                for p in ev["probes"]:
                    st.caption(f"Probe for hypothesis {p.get('hypothesis', 0) + 1}")
                    st.code(p["code"], language="python")
            if ev.get("code"):
                st.code(ev["code"], language="python")
            if ev.get("reflection"):
                st.info(ev["reflection"])
            if ev.get("flaky"):
                st.warning(f"Flaky: {ev['flaky']}")
            if ev.get("impact"):
                rows = [{k: r.get(k) for k in ("function", "file", "meaningful_inputs", "outputs_changed",
                                                "crashes_fixed", "new_crashes")} for r in ev["impact"]]
                st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
                for r in ev["impact"]:
                    for ex in r.get("examples", [])[:3]:
                        st.caption(f"{r['function']}{ex['input']}: {ex['before']} → {ex['after']}")
            if ev.get("mutation"):
                m = ev["mutation"]
                st.progress(m["killed"] / m["total"], text=f"Mutants caught: {m['killed']} / {m['total']}")
                st.dataframe(pd.DataFrame(m["results"]), hide_index=True, width="stretch")


def stream(payload, timeline):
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


left, right = st.columns([3, 2])
left.subheader("Agent timeline")
timeline = left.container()

if start:
    ss.events, ss.waiting = [], False
    try:
        ss.llm = make_llm()
    except LLMError as e:
        st.error(str(e))
        st.stop()
    ss.graph = build_graph(ss.llm, cfg, install_deps=install)
    ss.config = {"configurable": {"thread_id": uuid.uuid4().hex}, "recursion_limit": 100}
    payload = {"source": source}
    if issue.strip():
        payload["issue"] = issue.strip()
    with st.spinner("Agent running..."):
        try:
            stream(payload, timeline)
        except Exception as e:  # noqa: BLE001 - show any failure in the UI instead of a blank page
            st.exception(e)
else:
    for node, ev in ss.events:
        render_event(timeline, node, ev)

# ------------------------------------------------------------------ results
if ss.graph is not None:
    state = ss.graph.get_state(ss.config).values
    with right:
        st.subheader("Result")
        base, after = state.get("baseline") or {}, state.get("after") or {}
        m1, m2, m3 = st.columns(3)
        m1.metric("Failing before", len(base.get("failed", [])))
        m2.metric("Failing after", len(after.get("failed", [])) if after else "-")
        m3.metric("Attempts", state.get("attempt_no", 0))
        m4, m5, m6 = st.columns(3)
        m4.metric("Status", state.get("status", "-"))
        m5.metric("Confidence", state.get("confidence", "-"))
        m6.metric("LLM calls", ss.llm.usage.calls if ss.llm else 0)

        if ss.waiting:
            st.warning("Waiting for your review")
            note = st.text_input("Note for the agent (only for 'Retry')")
            b1, b2, b3 = st.columns(3)
            decision = None
            if b1.button("✅ Approve", type="primary", width="stretch"):
                decision = {"decision": "approve"}
            if b2.button("❌ Reject", width="stretch"):
                decision = {"decision": "reject"}
            if b3.button("🔁 Retry", width="stretch", disabled=not note):
                decision = {"decision": "retry", "note": note}
            if decision:
                with st.spinner("Continuing..."):
                    stream(Command(resume=decision), timeline)
                st.rerun()

        if state.get("pr"):
            pr = state["pr"]
            if pr.get("url"):
                st.success(f"Pull Request opened: {pr['url']}")
            else:
                st.success(f"Committed `{pr.get('commit', '')[:8]}` on `{pr.get('branch')}`")
                if pr.get("error"):
                    st.caption(pr["error"])
                patch = Path(pr.get("patch", ""))
                if patch.exists():
                    st.download_button("Download .patch", patch.read_text(), file_name=patch.name)

        if state.get("report"):
            st.download_button("Download report (Markdown)", state["report"], file_name="REPORT.md")
            with st.expander("Full report", expanded=True):
                st.markdown(state["report"])
