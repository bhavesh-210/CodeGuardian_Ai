"""The GitHub Action bot: runs the agent, stops at review, writes a PR comment + patch."""
import json

import codeguardian.ci as ci
from codeguardian.config import settings
from codeguardian.llm import ScriptedLLM

from test_agent_e2e import EX_SHOP_FIX, SHOP


def test_ci_bot_writes_comment_and_patch(tmp_path, monkeypatch, capsys):
    llm = ScriptedLLM({"hypothesize": ["[]"], "fix": [EX_SHOP_FIX], "explain": ["Off-by-one and missing key."]})
    monkeypatch.setattr(ci, "get_llm", lambda cfg: llm)
    monkeypatch.setattr(ci, "settings", settings.__class__(candidates=1, probes=False, repro_tests=False,
                                                           mutation=False, flaky_reruns=0, impact_samples=30))
    summary = tmp_path / "summary.md"
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"number": 7}}))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("CG_WORKSPACE", str(tmp_path / "runs"))
    monkeypatch.chdir(tmp_path)

    assert ci.main([str(SHOP)]) == 0
    text = summary.read_text()
    assert "found a fix" in text and "```diff" in text and "Off-by-one" in text
    assert "qty >= BULK_THRESHOLD" in (tmp_path / "codeguardian.patch").read_text()
    assert "comment not posted" in capsys.readouterr().out   # no token in tests: nothing is posted
