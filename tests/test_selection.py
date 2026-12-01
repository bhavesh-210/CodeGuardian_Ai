"""Big suites: candidates are screened with related tests only; the full suite still decides."""
from pathlib import Path

from codeguardian.agent.graph import build_graph
from codeguardian.config import Settings
from codeguardian.llm import ScriptedLLM
from codeguardian.tools.selection import _module_names, focus_tests


def test_module_names():
    assert _module_names("src/pkg/util.py") == {"pkg.util", "util"}
    assert _module_names("pkg/__init__.py") == {"pkg"}


def test_focus_keeps_failing_files_and_importers(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_a.py").write_text("from pkg.util import f\n")
    (tmp_path / "tests/test_b.py").write_text("import json\n")
    (tmp_path / "tests/test_c.py").write_text("from pkg import other\n")
    tests = ["tests/test_a.py::t1", "tests/test_b.py::t2", "tests/test_c.py::t3"]
    assert focus_tests(tmp_path, tests, ["tests/test_c.py::t3"], ["pkg/util.py"]) == [
        "tests/test_a.py", "tests/test_c.py"]


def _project(root: Path, n_unrelated: int) -> Path:
    root.mkdir(parents=True)
    (root / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (root / "other.py").write_text("def one():\n    return 1\n")
    (root / "test_calc.py").write_text("from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n")
    body = "".join(f"def test_one_{i}():\n    assert one() == 1\n\n" for i in range(n_unrelated))
    (root / "test_other.py").write_text("from other import one\n\n" + body)
    return root


def test_large_suite_screens_with_related_tests_then_runs_everything(tmp_path):
    proj = _project(tmp_path / "proj", 12)
    fix = "FILE: calc.py\n<<<<<<< SEARCH\n    return a - b\n=======\n    return a + b\n>>>>>>> REPLACE"
    cfg = Settings(workspace_root=str(tmp_path / "runs"), candidates=1, flaky_reruns=0, probes=False, bisect=False,
                   repro_tests=False, impact_samples=20, max_mutants=2, focus_threshold=5)
    graph = build_graph(ScriptedLLM({"hypothesize": ["[]"], "fix": [fix], "explain": ["x"]}), cfg,
                        auto_approve=True, install_deps=False)
    state = graph.invoke({"source": str(proj)}, {"configurable": {"thread_id": "focus"}})
    picked = next(e for e in state["log"] if e["node"] == "select_candidate")
    assert "screened with 1 related test files" in picked["msg"]
    assert state["status"] == "approved" and len(state["after"]["passed"]) == 13   # full suite on the chosen fix
