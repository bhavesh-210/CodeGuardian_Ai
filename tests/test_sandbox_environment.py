"""Exercise installation in a fresh target environment without package index access."""
import sys

from codeguardian.agent.graph import build_graph
from codeguardian.config import Settings
from codeguardian.llm import ScriptedLLM
from codeguardian.tools.sandbox import add_worktree, create_sandbox
from codeguardian.tools.test_runner import run_tests


def test_requirements_environment_has_agent_pytest_tools(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "requirements.txt").write_text("--no-index\n# No project dependencies.\n")
    (project / "test_app.py").write_text("def test_app(): assert True\n")
    sandbox = create_sandbox(str(project), str(tmp_path / "runs"))

    assert sandbox.python != sys.executable
    assert run_tests(sandbox).all_green
    assert not sandbox.git("status", "--porcelain").stdout


def test_install_error_is_reported_before_pytest(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "requirements.txt").write_text("--no-index\n./missing-1.0-py3-none-any.whl\n")
    (project / "test_app.py").write_text("def test_app(): assert True\n")
    model = ScriptedLLM({})
    graph = build_graph(model, Settings(workspace_root=str(tmp_path / "runs")))
    state = graph.invoke({"source": str(project)}, {"configurable": {"thread_id": "install"}})

    assert state["status"] == "error"
    assert "Could not install requirements.txt." in state["report"]
    assert "missing-1.0-py3-none-any.whl" in state["stop_reason"]
    assert not state.get("baseline")
    assert model.usage.calls == 0


def test_src_project_installs_but_runs_code_from_each_checkout(tmp_path):
    project = tmp_path / "project"
    code = project / "src" / "sample"
    code.mkdir(parents=True)
    (code / "__init__.py").write_text("VALUE = 1\n")
    (project / "pyproject.toml").write_text("""\
[build-system]
requires = []
build-backend = "backend"
backend-path = ["."]

[project]
name = "sample"
version = "1.0"
""")
    (project / "backend.py").write_text("""\
from pathlib import Path
from zipfile import ZipFile

def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    wheel_name = "sample-1.0-py3-none-any.whl"
    with ZipFile(Path(wheel_directory) / wheel_name, "w") as wheel:
        wheel.write("src/sample/__init__.py", "sample/__init__.py")
        info = "sample-1.0.dist-info/"
        wheel.writestr(info + "METADATA", "Metadata-Version: 2.1\\nName: sample\\nVersion: 1.0\\n")
        wheel.writestr(info + "WHEEL", "Wheel-Version: 1.0\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n")
        wheel.writestr(info + "RECORD", "")
    return wheel_name
""")
    (project / "test_app.py").write_text("""\
from importlib.metadata import version
from sample import VALUE

def test_installed(): assert version("sample") == "1.0"
def test_value(): assert VALUE == 2
""")
    sandbox = create_sandbox(str(project), str(tmp_path / "runs"))
    candidate = add_worktree(sandbox, "candidate")
    (candidate / "src/sample/__init__.py").write_text("VALUE = 2\n")

    assert run_tests(sandbox, cwd=candidate).all_green
    for checkout in (sandbox.baseline, sandbox.repo):
        result = run_tests(sandbox, cwd=checkout)
        assert result.passed == ["test_app.py::test_installed"]
        assert result.failed == ["test_app.py::test_value"]


def test_sandbox_commits_ignore_user_signing_and_hooks(tmp_path, monkeypatch):
    """A user with commit.gpgsign=true (and a git hook that rejects commits) must still get a
    working sandbox: the first commit used to fail silently, then the Fix step crashed with
    'git worktree add failed: invalid reference: HEAD'."""
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text("[user]\n\tname = Someone\n\temail = s@x\n[commit]\n\tgpgsign = true\n"
                         "[gpg]\n\tprogram = false\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    project = tmp_path / "project"
    (project / ".git" / "hooks").mkdir(parents=True)
    import subprocess
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    hook = project / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    (project / "app.py").write_text("def f(): return 1\n")
    (project / "test_app.py").write_text("from app import f\n\ndef test_f(): assert f() == 1\n")

    sandbox = create_sandbox(str(project), str(tmp_path / "runs"), install_deps=False)
    assert sandbox.git("rev-parse", "--verify", "-q", "HEAD").returncode == 0
    wt = add_worktree(sandbox, "candidate")      # the step that used to crash
    assert (wt / "app.py").exists()
    # the user's own config is untouched
    assert "gpgsign = true" in gitconfig.read_text()
