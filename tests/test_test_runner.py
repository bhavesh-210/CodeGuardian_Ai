"""Exercise pytest's real process and report through the sandbox runner."""
import pytest

from codeguardian.agent.graph import build_graph
from codeguardian.config import Settings
from codeguardian.llm import ScriptedLLM
from codeguardian.tools.sandbox import create_sandbox
from codeguardian.tools.test_runner import run_tests


def _project(tmp_path, files):
    project = tmp_path / "project"
    project.mkdir()
    for name, contents in files.items():
        (project / name).write_text(contents)
    return project


@pytest.mark.parametrize(("files", "status", "exit_code", "reason"), [
    ({"example.py": "VALUE = 1\n"}, "no_tests", 5, "No tests were collected"),
    ({"test_cases.py": "import pytest\n@pytest.mark.skip\ndef test_case(): pass\n"},
     "no_tests", 0, "No tests ran"),
    ({"test_cases.py": "def test_case(): pass\n",
      "conftest.py": "def pytest_sessionfinish(session, exitstatus):\n    session.exitstatus = 2\n"},
     "gave_up", 2, "pytest exited with code 2"),
])
def test_baseline_distinguishes_empty_skipped_and_interrupted(tmp_path, files, status, exit_code, reason):
    project = _project(tmp_path, files)
    cfg = Settings(workspace_root=str(tmp_path / "runs"))
    model = ScriptedLLM({})
    graph = build_graph(model, cfg, auto_approve=True, install_deps=False)
    state = graph.invoke({"source": str(project)}, {"configurable": {"thread_id": "baseline"}})

    assert state["status"] == status
    assert reason in state["stop_reason"]
    assert state["baseline"]["exit_code"] == exit_code
    assert model.usage.calls == 0


def test_runner_keeps_pytest_outcomes_and_fixture_errors(tmp_path):
    project = _project(tmp_path, {
        "pytest.ini": "[pytest]\naddopts = -x\n",
        "test_cases.py": """\
import pytest

@pytest.fixture
def broken_after():
    yield
    raise RuntimeError("could not close fixture")

def test_teardown(broken_after): pass
def test_pass(): pass

@pytest.mark.skip
def test_skip(): pass

@pytest.mark.xfail
def test_xfail(): assert False

@pytest.mark.xfail
def test_xpass(): pass
""",
    })
    sandbox = create_sandbox(str(project), str(tmp_path / "runs"), install_deps=False)
    result = run_tests(sandbox)

    assert result.complete and result.exit_code == 1
    assert result.total == 5
    assert result.passed == ["test_cases.py::test_pass"]
    assert result.skipped == ["test_cases.py::test_skip"]
    assert result.xfailed == ["test_cases.py::test_xfail"]
    assert result.xpassed == ["test_cases.py::test_xpass"]
    failure, = result.failures
    assert failure.phase == "teardown"
    assert (failure.exc_type, failure.message) == ("RuntimeError", "could not close fixture")

    subset = run_tests(sandbox, extra_args=["-k", "test_pass"])
    assert subset.complete and subset.all_green and subset.total == 1


def test_runner_records_outer_timeout_and_invalid_report(tmp_path):
    project = _project(tmp_path, {"test_cases.py": "import time\ndef test_wait(): time.sleep(5)\n"})
    sandbox = create_sandbox(str(project), str(tmp_path / "runs"), install_deps=False)
    result = run_tests(sandbox, suite_timeout=1)
    assert result.timed_out and not result.complete and "timeout" in result.run_error

    (sandbox.repo / "conftest.py").write_text("def pytest_json_modifyreport(json_report):\n    del json_report['tests']\n")
    (sandbox.repo / "test_cases.py").write_text("def test_pass(): pass\n")
    result = run_tests(sandbox)
    assert not result.complete and "Could not read pytest's report" in result.run_error
