"""Web API: start a run, follow it, review it, download the results (offline demo model)."""
import time
from pathlib import Path

from fastapi.testclient import TestClient

from codeguardian.web import server
from codeguardian.web.summary import explain_stop

client = TestClient(server.app)
SHOP = str(Path(__file__).resolve().parents[1] / "examples" / "shop")


def _wait(run_id, until, timeout=180):
    since, events, end = 0, [], time.time() + timeout
    while time.time() < end:
        data = client.get(f"/api/runs/{run_id}", params={"since": since}).json()
        since = data["next"]
        events += data["events"]
        if until(data["summary"]):
            return data["summary"], events
        time.sleep(0.2)
    raise AssertionError("run did not finish in time")


def test_config_lists_examples_and_providers():
    cfg = client.get("/api/config").json()
    assert {e["id"] for e in cfg["examples"]} == {"shop", "issue", "conflict", "missing"}
    assert all(Path(e["path"]).is_dir() for e in cfg["examples"])
    assert "slugify" in next(e for e in cfg["examples"] if e["id"] == "issue")["issue"]
    assert [p["name"] for p in cfg["providers"]] == ["Gemini", "Groq", "Ollama"]


def test_full_run_review_and_downloads(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "default_settings", server.default_settings.__class__(
        workspace_root=str(tmp_path), flaky_reruns=0, impact_samples=40, max_mutants=4))
    run_id = client.post("/api/runs", json={"source": SHOP, "demo": True,
                                            "settings": {"install_deps": False}}).json()["id"]
    summary, events = _wait(run_id, lambda s: s["waiting"])
    assert summary["status"] == "fixed" and summary["failing_before"] == 4 and summary["failing_after"] == 0
    assert [s["state"] for s in summary["stages"]] == ["done", "done", "done", "done", "active"]
    titles = [p["title"] for p in summary["proof"]]
    assert "Every test passes" in titles and "No cheating" in titles and "Cause confirmed" in titles
    assert "qty >= BULK_THRESHOLD" in summary["diff"]
    # the test bench gets every test with its result before and after
    by_name = {t["short"]: t for t in summary["tests"]}
    assert by_name["test_bulk_discount_at_threshold"] == {**by_name["test_bulk_discount_at_threshold"], "before": "fail", "after": "pass"}
    assert by_name["test_line_price_small"]["before"] == "pass"
    assert by_name["test_codeguardian_discount_starts_exactly_at_threshold"]["before"] == "new"
    assert by_name["test_codeguardian_discount_starts_exactly_at_threshold"]["after"] == "pass"
    assert {e["node"] for e in events} >= {"setup", "run_tests", "localize", "select_candidate", "impact"}
    # reviewing with "retry" needs a note
    assert client.post(f"/api/runs/{run_id}/review", json={"decision": "retry"}).status_code == 400
    assert client.post(f"/api/runs/{run_id}/review", json={"decision": "approve"}).json() == {"ok": True}
    summary, _ = _wait(run_id, lambda s: s["status"] == "approved" and not s["busy"])
    assert all(s["state"] == "done" for s in summary["stages"])
    assert client.get(f"/api/runs/{run_id}/report").text.startswith("# CodeGuardian report")
    assert "qty >= BULK_THRESHOLD" in client.get(f"/api/runs/{run_id}/patch").text
    # a second review is refused
    assert client.post(f"/api/runs/{run_id}/review", json={"decision": "approve"}).status_code == 409


def test_bad_input_is_explained():
    assert "Folder not found" in client.post("/api/runs", json={"source": "/no/such/dir"}).json()["detail"]
    assert "Enter a project" in client.post("/api/runs", json={"source": "  "}).json()["detail"]
    assert client.get("/api/runs/nope").status_code == 404


def test_stop_reason_is_made_readable():
    raw = ("Tests could not be collected (import error, missing dependency or syntax error):\n"
           "tests/test_x.py: ImportError while importing...\nE   ModuleNotFoundError: No module named 'fancy'\n")
    short, detail = explain_stop(raw)
    assert "ModuleNotFoundError: No module named 'fancy'" in short and detail == raw
