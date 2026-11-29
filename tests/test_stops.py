"""The agent must stop and explain on problems it cannot or should not fix."""
from pathlib import Path

from codeguardian.agent.graph import build_graph
from codeguardian.config import Settings
from codeguardian.llm import ScriptedLLM

EX = Path(__file__).resolve().parents[1] / "examples"
FIX = "ROOT CAUSE: x\nFILE: scoring.py\n<<<<<<< SEARCH\n    return points * 2\n=======\n    return points * {}\n>>>>>>> REPLACE"


def _run(project, llm, tmp_path):
    cfg = Settings(workspace_root=str(tmp_path), flaky_reruns=0, candidates=1, probes=False)
    g = build_graph(llm, cfg, auto_approve=True, install_deps=False)
    return g.invoke({"source": str(EX / project)}, {"configurable": {"thread_id": project}, "recursion_limit": 80})


def test_missing_dependency_stops_without_llm(tmp_path):
    llm = ScriptedLLM({})
    final = _run("unsolvable_missing_dep", llm, tmp_path)
    assert final["status"] == "gave_up"
    assert "could not be collected" in final["stop_reason"]
    assert llm.usage.calls == 0  # no wasted LLM calls


def test_conflicting_tests_are_flagged(tmp_path):
    llm = ScriptedLLM({"hypothesize": ["[]"], "fix": [FIX.format(3), FIX.format(4), FIX.format(5)],
                       "reflect": ["contradiction"]})
    final = _run("conflicting_tests", llm, tmp_path)
    assert final["status"] == "gave_up"
    assert "contradict" in final["stop_reason"]


def test_passing_project_has_nothing_to_fix(tmp_path):
    proj = tmp_path / "ok"
    (proj / "tests").mkdir(parents=True)
    (proj / "tests" / "test_ok.py").write_text("def test_ok():\n    assert True\n")
    cfg = Settings(workspace_root=str(tmp_path / "runs"), flaky_reruns=0)
    g = build_graph(ScriptedLLM({}), cfg, auto_approve=True, install_deps=False)
    final = g.invoke({"source": str(proj)}, {"configurable": {"thread_id": "ok"}})
    assert final["status"] == "nothing_to_fix"
