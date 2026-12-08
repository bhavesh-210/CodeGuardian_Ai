import pytest

from codeguardian import cli
from codeguardian.config import Settings


@pytest.mark.parametrize(("test_code", "status", "exit_code"), [
    ("def test_example(): assert True\n", "tests_passed", 0),
    ("def test_example(): assert False\n", "tests_failed", 1),
    ("import pytest\n@pytest.mark.skip\ndef test_example(): pass\n", "no_tests", 5),
])
def test_cli_tests_only_returns_test_verdict(tmp_path, monkeypatch, capsys, test_code, status, exit_code):
    project = tmp_path / "project"
    project.mkdir()
    (project / "test_example.py").write_text(test_code)
    monkeypatch.setattr(cli, "settings", Settings(workspace_root=str(tmp_path / "runs")))

    def unexpected_model(config):
        pytest.fail("test-only mode must not initialize a model")

    monkeypatch.setattr(cli, "get_llm", unexpected_model)
    assert cli.main([str(project), "--test-only", "--no-install"]) == exit_code
    assert f"Status: {status}" in capsys.readouterr().out


def _closed_stdin(prompt=""):
    raise EOFError


def test_bug_prompt_stops_when_stdin_is_closed(monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", _closed_stdin)
    bugs = [{"id": 1, "title": "x", "file": "a.py", "line": 1, "function": "f", "confidence": "confirmed",
             "code": "", "cause": "", "tests": ["t::test_a"]}]
    assert cli._ask_bugs(bugs, interactive=True) == {"decision": "stop"}
    assert "--auto-approve" in capsys.readouterr().out


def test_prompt_returns_none_on_eof(monkeypatch):
    monkeypatch.setattr("builtins.input", _closed_stdin)
    assert cli._prompt("Approve? ") is None
