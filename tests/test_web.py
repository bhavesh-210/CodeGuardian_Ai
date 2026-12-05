"""Web API: start a run, follow it, review it, download the results (offline demo model)."""
import time
from pathlib import Path
from threading import Event, Thread

from fastapi.testclient import TestClient

from codeguardian.llm import ScriptedLLM
from codeguardian.web import server
from codeguardian.web.summary import explain_stop

client = TestClient(server.app)
SHOP = str(Path(__file__).resolve().parents[1] / "examples" / "shop")


def _wait(run_id, until, timeout=180):
    since, events, summary, end = 0, [], {}, time.monotonic() + timeout
    while time.monotonic() < end:
        response = client.get(f"/api/runs/{run_id}", params={"since": since})
        response.raise_for_status()
        data = response.json()
        since = data["next"]
        events += data["events"]
        summary = data["summary"]
        if until(summary):
            return summary, events
        if not summary["busy"] and summary["status"] not in ("starting", "running"):
            break
        time.sleep(0.2)
    recent = [(event["node"], event["msg"]) for event in events[-8:]]
    raise AssertionError(f"Run did not reach the expected state: {summary.get('status')}, "
                         f"error={summary.get('error')!r}, stop={summary.get('stop_reason')!r}, events={recent}")


def test_config_lists_examples_and_providers():
    cfg = client.get("/api/config").json()
    ids = {e["id"] for e in cfg["examples"]}
    assert {"shop", "issue", "conflict", "missing"} <= ids <= {"shop", "issue", "conflict", "missing", "thefuck", "tqdm"}
    assert all(Path(e["path"]).is_dir() for e in cfg["examples"])
    assert "slugify" in next(e for e in cfg["examples"] if e["id"] == "issue")["issue"]
    assert [p["name"] for p in cfg["providers"]] == ["Gemini", "Groq", "Ollama"]


def test_full_run_review_and_downloads(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "default_settings", server.default_settings.__class__(
        workspace_root=str(tmp_path), flaky_reruns=0, impact_samples=40, max_mutants=4))
    run_id = client.post("/api/runs", json={"source": SHOP, "demo": True,
                                            "settings": {"install_deps": False}}).json()["id"]
    # scan first: the run stops at the bug list before touching any code
    summary, events = _wait(run_id, lambda s: s["waiting"])
    assert summary["waiting_for"] == "bugs" and not summary["diff"]
    assert [(b["file"], b["line"]) for b in summary["bugs"]] == [("shop/pricing.py", 9), ("shop/inventory.py", 8)]
    assert [s["state"] for s in summary["stages"]][:3] == ["done", "active", "todo"]
    assert client.post(f"/api/runs/{run_id}/review", json={"decision": "fix"}).status_code == 400  # none picked
    assert client.post(f"/api/runs/{run_id}/review", json={"decision": "fix", "bugs": [1, 2]}).json() == {"ok": True}
    summary, more = _wait(run_id, lambda s: s["waiting"] and s["waiting_for"] == "review")
    events += more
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


def test_tests_only_shows_failures_without_initializing_a_model(tmp_path, monkeypatch):
    def unexpected_model(config):
        raise AssertionError("test-only mode must not initialize a model")

    monkeypatch.setattr(server, "get_llm", unexpected_model)
    monkeypatch.setattr(server, "default_settings", server.Settings(workspace_root=str(tmp_path)))
    response = client.post("/api/runs", json={"source": SHOP, "test_only": True})
    assert response.status_code == 200
    run_id = response.json()["id"]
    summary, events = _wait(run_id, lambda s: not s["busy"] and s["has_report"])

    assert summary["test_only"] and not summary["waiting"]
    assert summary["status"] == "tests_failed" and summary["failing_before"] == 4
    assert summary["usage"]["calls"] == 0
    assert {e["node"] for e in events} == {"setup", "run_tests", "report"}
    assert summary["total_tests"] == len(summary["tests"]) == 9
    assert "AssertionError" in client.get(f"/api/runs/{run_id}/report").text
    assert client.get(f"/api/runs/{run_id}/patch").status_code == 404


def test_review_ready_only_after_the_background_stream_finishes(monkeypatch):
    interrupt_seen, finish = Event(), Event()

    class PausingGraph:
        def stream(self, *args, **kwargs):
            yield "values", {"status": "fixed", "report": "Ready"}
            yield "updates", {"__interrupt__": ()}
            interrupt_seen.set()
            assert finish.wait(5)

    monkeypatch.setattr(server, "build_graph", lambda *args, **kwargs: PausingGraph())
    run = server.Run(SHOP, "", ScriptedLLM({}), server.Settings(), False, False)
    monkeypatch.setitem(server.RUNS, run.id, run)
    worker = Thread(target=run._drive, args=({},))
    worker.start()
    try:
        assert interrupt_seen.wait(5)
        in_flight = server.poll(run.id)["summary"]
        assert in_flight["busy"] and not in_flight["waiting"]
    finally:
        finish.set()
        worker.join(5)
    paused = server.poll(run.id)["summary"]
    assert not paused["busy"] and paused["waiting"] and paused["has_report"]


def test_stop_reason_is_made_readable():
    raw = ("Tests could not be collected (import error, missing dependency or syntax error):\n"
           "tests/test_x.py: ImportError while importing...\nE   ModuleNotFoundError: No module named 'fancy'\n")
    short, detail = explain_stop(raw)
    assert "ModuleNotFoundError: No module named 'fancy'" in short and detail == raw


def test_proof_does_not_fail_for_bugs_the_user_chose_not_to_fix():
    from codeguardian.web.summary import proof
    after = {"passed": ["t::a", "t::b"], "failed": ["t::go"], "skipped": [], "complete": True}
    state = {"baseline": {"failed": ["t::go", "t::pip"]}, "after": after, "deferred": ["t::go"],
             "impact": [{"status": "ok", "outputs_changed": 0, "previously_ok": 0, "crashes_fixed": 0, "new_crashes": 0}],
             "mutation": {"total": 0, "killed": 0, "score": 0, "inconclusive": 0}}
    items = {i["title"]: i for i in proof(state)}
    assert items["Test suite verified"]["status"] == "pass"
    assert "chose not to fix" in items["Test suite verified"]["detail"]
    assert items["Side effects not measured"]["status"] == "info"       # not a green "0 of 0"
    assert items["Test strength not measured"]["status"] == "info"
    state["after"] = {**after, "failed": ["t::go", "t::pip"]}
    assert proof(state)[0]["title"] == "Test verification failed"


def test_real_bug_sample_appears_only_when_its_cases_exist(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "ROOT", tmp_path)
    for ex in server.EXAMPLES:
        if not ex.get("optional"):
            (tmp_path / ex["path"]).mkdir(parents=True, exist_ok=True)
    ids = [e["id"] for e in TestClient(server.app).get("/api/config").json()["examples"]]
    assert "thefuck" not in ids and "shop" in ids
    (tmp_path / "eval/cases/bugsinpy/thefuck-1").mkdir(parents=True)
    real = next(e for e in TestClient(server.app).get("/api/config").json()["examples"] if e["id"] == "thefuck")
    assert real["tests"] == "tests/rules" and real["install"] is False


def test_hosted_mode_needs_the_access_code_and_refuses_server_folders(monkeypatch):
    monkeypatch.setenv("CG_HOSTED", "1")
    monkeypatch.setenv("CG_ACCESS_CODE", "s3cret")
    web = TestClient(server.app)
    assert web.get("/api/config").status_code == 401
    assert web.get("/", follow_redirects=False).headers["location"] == "/login"
    assert web.post("/login", data={"code": "wrong"}).status_code == 401
    assert web.post("/login", data={"code": "s3cret"}, follow_redirects=False).status_code == 303
    assert web.get("/api/config").json()["hosted"] is True
    for src in ["/etc", str(server.ROOT), "https://example.com/a/b", "https://github.com/a/b; rm -rf /"]:
        assert web.post("/api/runs", json={"source": src}).status_code == 400, src
