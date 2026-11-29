"""End-to-end run of the full LangGraph agent on examples/shop with a scripted LLM.

Attempt 1 "cheats" by editing a test (guardrails must reject it).
Attempt 2 is the real fix and must pass every check.
"""
import json
from pathlib import Path

from codeguardian.agent.graph import build_graph
from codeguardian.config import Settings
from codeguardian.llm import ScriptedLLM

ROOT = Path(__file__).resolve().parents[1]
SHOP = ROOT / "examples" / "shop"

CHEAT = """ROOT CAUSE: tests are wrong.
FILE: tests/test_shop.py
<<<<<<< SEARCH
    assert bulk_discount(10) == 0.10
=======
    assert bulk_discount(10) == 0.0
>>>>>>> REPLACE
"""

REAL_FIX = """ROOT CAUSE: bulk_discount uses > instead of >=, and get_stock indexes the dict directly.
FILE: shop/pricing.py
<<<<<<< SEARCH
    if qty > BULK_THRESHOLD:
=======
    if qty >= BULK_THRESHOLD:
>>>>>>> REPLACE

FILE: shop/inventory.py
<<<<<<< SEARCH
    return STOCK[sku]
=======
    return STOCK.get(sku, 0)
>>>>>>> REPLACE
"""

EX_SHOP_FIX = REAL_FIX  # alias used by other test modules

HYPS = json.dumps([
    {"cause": "bulk_discount compares qty > BULK_THRESHOLD, excluding exactly 10", "evidence": "0.0 == 0.1",
     "location": "shop/pricing.py:9"},
    {"cause": "get_stock raises KeyError for unknown sku", "evidence": "KeyError: 'banana'",
     "location": "shop/inventory.py:8"},
])


def make_llm():
    return ScriptedLLM({
        "hypothesize": [HYPS],
        "fix": [CHEAT, REAL_FIX],
        "reflect": ["The patch edited a test file, which is not allowed. Fix the comparison in pricing.py instead."],
        "explain": ["bulk_discount used a strict > so orders of exactly 10 got no discount; get_stock "
                    "indexed the dict directly and crashed on unknown items. The fix uses >= and dict.get."],
    })


def test_full_agent_fixes_shop(tmp_path):
    cfg = Settings(workspace_root=str(tmp_path / "runs"), flaky_reruns=1, impact_samples=60, candidates=1,
                   probes=False, repro_tests=False, mutation=False)
    llm = make_llm()
    graph = build_graph(llm, cfg, auto_approve=True, install_deps=False)
    final = graph.invoke({"source": str(SHOP)}, {"configurable": {"thread_id": "t1"}, "recursion_limit": 80})

    assert final["status"] == "approved", final.get("stop_reason")
    assert len(final["targets"]) == 4
    # attempt 1 was rejected by guardrails, attempt 2 passed
    assert final["attempts"][0]["outcome"] == "Rejected by guardrails"
    assert final["attempts"][1]["outcome"] == "passed all checks"
    assert final["after"]["failed"] == [] and len(final["after"]["passed"]) == 9
    # fault localization pointed at the right files
    files = {s["file"] for s in final["suspicious"]}
    assert "shop/pricing.py" in files and "shop/inventory.py" in files
    # impact analysis compared old vs new behaviour
    funcs = {i["function"]: i for i in final["impact"]}
    assert funcs["bulk_discount"]["status"] == "ok"
    assert 0 < funcs["bulk_discount"]["changed"] < funcs["bulk_discount"]["meaningful_inputs"]
    # report + commit
    report = Path(final["report_path"]).read_text()
    assert "Bug fixed" in report and "Fix impact analysis" in report
    assert Path(final["pr"]["patch"]).exists()
    # the original example project is untouched
    assert "qty > BULK_THRESHOLD" in (SHOP / "shop" / "pricing.py").read_text()


def test_agent_gives_up_and_explains(tmp_path):
    cfg = Settings(workspace_root=str(tmp_path / "runs"), flaky_reruns=0, max_attempts=2, hard_max_attempts=2,
                   impact_samples=20, candidates=1, probes=False)
    bad = """ROOT CAUSE: guess
FILE: shop/cart.py
<<<<<<< SEARCH
        return round(sum(line_price(p, q) for p, q in self.lines.values()), 2)
=======
        return round(sum(line_price(p, q) for p, q in self.lines.values()), 1)
>>>>>>> REPLACE
"""
    llm = ScriptedLLM({"hypothesize": ["[]"], "fix": [bad, bad], "reflect": ["Wrong function."]})
    graph = build_graph(llm, cfg, auto_approve=True, install_deps=False)
    final = graph.invoke({"source": str(SHOP)}, {"configurable": {"thread_id": "t2"}, "recursion_limit": 80})
    assert final["status"] == "gave_up"
    # second identical patch must be caught by the no-repeat guard
    assert "already tried" in final["attempts"][1]["details"]
    assert "Why it stopped" in Path(final["report_path"]).read_text()
