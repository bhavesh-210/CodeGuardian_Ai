"""End-to-end tests for the advanced features: probes, best-of-N, regression test,
mutation check, git bisect bug origin, and issue-to-test mode."""
import json
import subprocess
from pathlib import Path

from codeguardian.agent.graph import build_graph
from codeguardian.config import Settings
from codeguardian.llm import ScriptedLLM

from test_agent_e2e import CHEAT, HYPS, REAL_FIX

EX = Path(__file__).resolve().parents[1] / "examples"

PROBES = json.dumps([
    {"hypothesis": 0, "code": "from shop.pricing import bulk_discount\nprint('bulk_discount(10) =', bulk_discount(10))"},
    {"hypothesis": 1, "code": "from shop.inventory import get_stock\ntry:\n    get_stock('banana')\nexcept KeyError as e:\n"
                              "    print('KeyError', e)"},
])
VERDICTS = json.dumps([
    {"hypothesis": 0, "verdict": "confirmed", "why": "bulk_discount(10) printed 0.0, not 0.1"},
    {"hypothesis": 1, "verdict": "confirmed", "why": "get_stock raised KeyError for an unknown sku"},
])
REPRO = '''```python
from shop.pricing import bulk_discount
from shop.inventory import get_stock


def test_codeguardian_exact_threshold():
    assert bulk_discount(10) == 0.10
    assert bulk_discount(9) == 0.0


def test_codeguardian_unknown_sku():
    assert get_stock("kiwi") == 0
```'''


def _invoke(project, llm, cfg, issue=None):
    g = build_graph(llm, cfg, auto_approve=True, install_deps=False)
    payload = {"source": str(project)}
    if issue:
        payload["issue"] = issue
    return g.invoke(payload, {"configurable": {"thread_id": str(project)}, "recursion_limit": 100})


def test_all_features_together(tmp_path):
    cfg = Settings(workspace_root=str(tmp_path), flaky_reruns=1, impact_samples=60, candidates=2,
                   probes=True, repro_tests=True, mutation=True, max_mutants=6)
    llm = ScriptedLLM({"hypothesize": [HYPS], "probe": [PROBES], "judge": [VERDICTS],
                       "fix": [CHEAT, REAL_FIX], "repro": [REPRO], "explain": ["Boundary + missing key."]})
    final = _invoke(EX / "shop", llm, cfg)

    assert final["status"] == "approved", final.get("stop_reason")
    # best-of-N: candidate 1 cheats (edits a test), candidate 2 is real -> fixed in ONE attempt
    assert final["attempt_no"] == 1
    assert final["candidate_table"]["picked"] == 2
    assert final["candidate_table"]["rows"][0]["guardrails"] is False
    # probes ran in the sandbox and confirmed the hypotheses
    assert final["hypotheses"][0]["verdict"] == "confirmed"
    assert "bulk_discount(10) = 0.0" in final["hypotheses"][0]["probe_output"]
    # regression test was proven and is part of the fix
    assert final["repro"]["status"] == "added"
    assert any("test_codeguardian_" in f for f in final["candidate_files"])
    assert set(final["repro"]["tests"]).issubset(final["after"]["passed"])
    # mutation testing ran on the fixed lines
    assert final["mutation"]["total"] > 0
    report = Path(final["report_path"]).read_text()
    for section in ("Candidate fixes compared", "Regression test", "Test strength", "[confirmed]"):
        assert section in report


def test_issue_to_test_mode(tmp_path):
    issue = (EX / "issue_demo" / "ISSUE.md").read_text()
    issue_test = '''```python
from textutils import slugify


def test_issue_double_space():
    assert slugify("Hello  World") == "hello-world"
```'''
    fix = """ROOT CAUSE: splitting on a single space keeps empty words.
FILE: textutils.py
<<<<<<< SEARCH
    words = re.split(r" ", title.strip().lower())
=======
    words = title.strip().lower().split()
>>>>>>> REPLACE
"""
    cfg = Settings(workspace_root=str(tmp_path), flaky_reruns=0, candidates=1, probes=False, repro_tests=False,
                   mutation=False, impact_samples=40)
    llm = ScriptedLLM({"issue_test": [issue_test], "hypothesize": ["[]"], "fix": [fix], "explain": ["x"]})
    final = _invoke(EX / "issue_demo", llm, cfg, issue=issue)
    assert final["issue_test"]["status"] == "added"
    assert final["targets"] == [final["issue_test"]["path"] + "::test_issue_double_space"]
    assert final["status"] == "approved"
    # the patch ships the fix together with the test that reproduces the reported bug
    assert "textutils.py" in final["candidate_files"]
    assert final["issue_test"]["path"] in final["candidate_files"]


def test_issue_that_cannot_be_reproduced(tmp_path):
    passing = "```python\nfrom textutils import slugify\n\ndef test_issue_ok():\n    assert slugify('a b') == 'a-b'\n```"
    cfg = Settings(workspace_root=str(tmp_path), flaky_reruns=0, candidates=1)
    final = _invoke(EX / "issue_demo", ScriptedLLM({"issue_test": [passing]}), cfg, issue="something is wrong")
    assert final["status"] == "nothing_to_fix"
    assert "not reproduced" in final["stop_reason"]


def _git_project(path: Path) -> Path:
    (path / "tests").mkdir(parents=True)

    def commit(msg):
        subprocess.run(["git", "add", "-A"], cwd=path, check=True)
        subprocess.run(["git", "-c", "user.name=dev", "-c", "user.email=dev@x", "commit", "-qm", msg], cwd=path, check=True)

    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    (path / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    (path / "tests" / "test_calc.py").write_text("from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n")
    commit("initial calculator")
    (path / "README.md").write_text("calc\n")
    commit("add readme")
    (path / "calc.py").write_text("def add(a, b):\n    return a - b  # faster?\n")
    commit("optimise add")
    (path / "NOTES.md").write_text("n\n")
    commit("notes")
    return path


def test_bisect_finds_bug_origin(tmp_path):
    proj = _git_project(tmp_path / "calc")
    fix = "ROOT CAUSE: x\nFILE: calc.py\n<<<<<<< SEARCH\n    return a - b  # faster?\n=======\n    return a + b\n>>>>>>> REPLACE"
    cfg = Settings(workspace_root=str(tmp_path / "runs"), flaky_reruns=0, candidates=1, probes=False,
                   repro_tests=False, mutation=False, bisect=True, impact_samples=30)
    final = _invoke(proj, ScriptedLLM({"hypothesize": ["[]"], "fix": [fix], "explain": ["x"]}), cfg)
    assert final["origin"]["found"] is True, final["origin"]
    assert final["origin"]["subject"] == "optimise add"
    assert "Where the bug came from" in Path(final["report_path"]).read_text()
    assert final["status"] == "approved"
