"""Verify that reports use comparable test runs and the final suite."""
from codeguardian.agent.graph import build_graph
from codeguardian.config import Settings
from codeguardian.llm import ScriptedLLM
from codeguardian.tools.flaky import detect_flaky
from codeguardian.tools.repro import verify_repro
from codeguardian.tools.sandbox import Sandbox, create_sandbox
from codeguardian.tools.test_runner import run_tests


def test_suite_order_failure_is_not_classified_as_flaky(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "test_cases.py").write_text("""\
values = []

def test_seed():
    values.append(1)

def test_requires_empty_list():
    assert not values
""")
    sandbox = create_sandbox(str(project), str(tmp_path / "runs"), install_deps=False)
    initial = run_tests(sandbox)
    assert initial.failed == ["test_cases.py::test_requires_empty_list"]
    assert run_tests(sandbox, nodeids=initial.failed).all_green
    assert detect_flaky(sandbox, initial.failed, reruns=2) == {}


def test_regression_proof_requires_an_executed_baseline_failure(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "value.py").write_text("answer = 4\n")
    sandbox = create_sandbox(str(project), str(tmp_path / "runs"), install_deps=False)
    (sandbox.repo / "value.py").write_text("answer = 4\nrenamed_answer = 4\n")
    new_test = "from value import renamed_answer\ndef test_value(): assert renamed_answer == 4\n"
    result = verify_repro(sandbox, new_test, "test_generated.py")
    assert result["status"] == "rejected"
    assert "could not run on the original code" in result["reason"]
    assert not (sandbox.repo / "test_generated.py").exists()
    assert not (sandbox.baseline / "test_generated.py").exists()


def test_generated_test_that_breaks_the_full_suite_is_removed(tmp_path):
    project = tmp_path / "project"
    specs = project / "spec"
    specs.mkdir(parents=True)
    (project / "pytest.ini").write_text("[pytest]\ntestpaths = spec\n")
    (project / "value.py").write_text("corrected = False\nshared = []\n")
    (specs / "test_original.py").write_text("""\
import value

def test_main():
    assert value.corrected
    assert not value.shared
""")
    patch = "FILE: value.py\n<<<<<<< SEARCH\ncorrected = False\n=======\ncorrected = True\n>>>>>>> REPLACE"
    repro = """\
import value

def test_generated():
    assert value.corrected
    value.shared.append(1)
"""
    model = ScriptedLLM({"fix": [patch], "repro": [repro]})
    cfg = Settings(workspace_root=str(tmp_path / "runs"), candidates=1, flaky_reruns=0,
                   probes=False, mutation=False)
    graph = build_graph(model, cfg, auto_approve=True, install_deps=False)
    state = graph.invoke({"source": str(project)}, {"configurable": {"thread_id": "regression"}})

    assert state["status"] == "approved"
    assert state["repro"]["status"] == "rejected"
    assert "target test(s) still fail" in state["repro"]["reason"]
    assert state["after"]["passed"] == ["spec/test_original.py::test_main"]
    assert state["candidate_files"] == ["value.py"]
    sb = Sandbox.from_dict(state["sandbox"])
    assert list((sb.repo / "spec").glob("test_codeguardian_*")) == []
    assert run_tests(sb).all_green
