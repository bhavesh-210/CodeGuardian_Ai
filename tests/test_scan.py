"""Scan first, fix on approval: the agent lists the bugs (file, line, cause) before changing code."""
import shutil
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from codeguardian.agent.graph import build_graph
from codeguardian.config import Settings
from codeguardian.demo import make_demo_llm
from codeguardian.llm import ScriptedLLM
from codeguardian.tools.bugs import build_bug_list

SHOP = Path(__file__).resolve().parents[1] / "examples" / "shop"
PRICING = ["tests/test_shop.py::test_bulk_discount_at_threshold", "tests/test_shop.py::test_cart_total_with_bulk_line"]
STOCK = ["tests/test_shop.py::test_stock_unknown_item_is_zero", "tests/test_shop.py::test_can_ship_unknown_item"]


def _cfg(tmp_path, **kw):
    return Settings(workspace_root=str(tmp_path / "runs"), flaky_reruns=0, bisect=False, impact_samples=30,
                    max_mutants=3, **kw)


def _shop(tmp_path):
    dst = tmp_path / "shop"
    shutil.copytree(SHOP, dst)
    return dst


def test_scan_only_reports_bugs_and_changes_nothing(tmp_path):
    proj = _shop(tmp_path)
    graph = build_graph(make_demo_llm(), _cfg(tmp_path), install_deps=False, scan_only=True)
    state = graph.invoke({"source": str(proj)}, {"configurable": {"thread_id": "scan"}})
    assert state["status"] == "diagnosed"
    bugs = state["bugs"]
    assert [(b["file"], b["line"], b["function"]) for b in bugs] == [
        ("shop/pricing.py", 9, "bulk_discount"), ("shop/inventory.py", 8, "get_stock")]
    assert bugs[0]["code"] == "if qty > BULK_THRESHOLD:" and set(bugs[0]["tests"]) == set(PRICING)
    assert set(bugs[1]["tests"]) == set(STOCK) and bugs[1]["confidence"] == "confirmed"
    assert not state.get("candidate_diff") and not state.get("attempts")
    assert "Bugs found: 2" in state["report"] and "shop/inventory.py:8" in Path(state["bugs_path"]).read_text()
    assert (proj / "shop" / "pricing.py").read_text() == (SHOP / "shop" / "pricing.py").read_text()


def test_user_picks_one_bug_and_only_that_one_is_targeted(tmp_path):
    graph = build_graph(make_demo_llm(), _cfg(tmp_path, candidates=1, mutation=False, repro_tests=False),
                        install_deps=False, checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "pick"}}
    for _ in graph.stream({"source": str(_shop(tmp_path))}, config):
        pass
    pending = graph.get_state(config).tasks[0].interrupts[0].value
    assert pending["kind"] == "bugs" and len(pending["bugs"]) == 2
    for _ in graph.stream(Command(resume={"decision": "fix", "bugs": [2]}), config):
        pass
    state = graph.get_state(config).values
    assert state["targets"] == STOCK and state["deferred"] == PRICING
    assert state["status"] == "fixed"


def test_stop_after_scan(tmp_path):
    graph = build_graph(make_demo_llm(), _cfg(tmp_path), install_deps=False, checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "stop"}}
    for _ in graph.stream({"source": str(_shop(tmp_path))}, config):
        pass
    for _ in graph.stream(Command(resume={"decision": "stop"}), config):
        pass
    state = graph.get_state(config).values
    assert state["status"] == "diagnosed" and not state.get("attempts")


def test_model_claims_are_checked_against_the_repo(tmp_path):
    proj = _shop(tmp_path)
    failures = [{"nodeid": t, "exc_type": "AssertionError", "message": "", "frames": [], "longrepr": ""}
                for t in PRICING]
    proposed = [
        {"title": "made up", "file": "shop/nope.py", "line": 3, "tests": PRICING},            # file does not exist
        {"title": "test file", "file": "tests/test_shop.py", "line": 12, "tests": PRICING},   # tests are the spec
        {"title": "bad line", "file": "shop/pricing.py", "line": 999, "tests": PRICING},      # past end of file
        {"title": "real", "file": "shop/pricing.py", "line": 9, "cause": "uses >", "tests": PRICING + ["x::y"]},
    ]
    bugs = build_bug_list(proj, proposed, failures, [], [], None)
    assert len(bugs) == 1 and bugs[0]["title"] == "real" and bugs[0]["tests"] == PRICING  # unknown test dropped


def test_without_a_model_answer_bugs_are_grouped_by_function(tmp_path):
    graph = build_graph(ScriptedLLM({"hypothesize": ["[]"]}), _cfg(tmp_path, probes=False), install_deps=False,
                        scan_only=True)
    state = graph.invoke({"source": str(_shop(tmp_path))}, {"configurable": {"thread_id": "fallback"}})
    stock = next(b for b in state["bugs"] if b["file"] == "shop/inventory.py")
    assert stock["line"] == 8 and set(stock["tests"]) == set(STOCK) and stock["confidence"] == "confirmed"
    assert all(b["file"] and not b["file"].startswith("tests/") for b in state["bugs"])
