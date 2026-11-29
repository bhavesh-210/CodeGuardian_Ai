"""Small models often fix one bug at a time. A fix that turns some failing tests green without
breaking anything is kept as a checkpoint, and the next attempt works on the rest."""
from pathlib import Path

from codeguardian.agent.graph import build_graph
from codeguardian.config import Settings
from codeguardian.llm import ScriptedLLM
from codeguardian.tools.patcher import parse_edits

SHOP = Path(__file__).resolve().parents[1] / "examples" / "shop"

# written the way a small local model tends to: "File:" in mixed case, a code fence, line numbers copied
ONLY_PRICING = """The discount boundary is wrong.
File: shop/pricing.py
```python
<<<<<<< SEARCH
   9 |     if qty > BULK_THRESHOLD:
=======
   9 |     if qty >= BULK_THRESHOLD:
>>>>>>> REPLACE
```"""
ONLY_INVENTORY = """**FILE:** `shop/inventory.py`
<<<<<<< SEARCH
    return STOCK[sku]
=======
    return STOCK.get(sku, 0)
>>>>>>> REPLACE"""


def test_small_model_formats_are_understood():
    a, = parse_edits(ONLY_PRICING)
    assert (a.file, a.search.strip(), a.replace.strip()) == ("shop/pricing.py", "if qty > BULK_THRESHOLD:",
                                                             "if qty >= BULK_THRESHOLD:")
    b, = parse_edits(ONLY_INVENTORY)
    assert b.file == "shop/inventory.py"


def test_partial_fixes_are_kept_and_combined(tmp_path):
    cfg = Settings(workspace_root=str(tmp_path), flaky_reruns=0, candidates=1, probes=False, repro_tests=False,
                   mutation=False, impact_samples=40, max_attempts=3, hard_max_attempts=4)
    llm = ScriptedLLM({"hypothesize": ["[]"], "fix": [ONLY_PRICING, ONLY_INVENTORY], "explain": ["x"]})
    g = build_graph(llm, cfg, auto_approve=True, install_deps=False)
    final = g.invoke({"source": str(SHOP)}, {"configurable": {"thread_id": "partial"}, "recursion_limit": 120})

    assert final["status"] == "approved", final.get("stop_reason")
    assert final["attempts"][0]["outcome"] == "Partial fix kept: fixed 2 of 4 failing tests"
    assert final["attempts"][1]["outcome"] == "passed all checks"
    assert len(final["checkpoints"]) == 1
    # the final change and the exported patch contain BOTH fixes
    assert "qty >= BULK_THRESHOLD" in final["candidate_diff"] and "STOCK.get(sku, 0)" in final["candidate_diff"]
    patch = Path(final["pr"]["patch"]).read_text()
    assert "qty >= BULK_THRESHOLD" in patch and "STOCK.get(sku, 0)" in patch
    assert final["after"]["failed"] == []
    assert {e["node"] for e in final["log"]} >= {"checkpoint"}


def test_partial_fix_that_breaks_something_is_not_kept(tmp_path):
    breaks = """FILE: shop/pricing.py
<<<<<<< SEARCH
    if qty > BULK_THRESHOLD:
        return BULK_RATE
    return 0.0
=======
    return BULK_RATE
>>>>>>> REPLACE"""
    cfg = Settings(workspace_root=str(tmp_path), flaky_reruns=0, candidates=1, probes=False, max_attempts=1,
                   hard_max_attempts=1)
    g = build_graph(ScriptedLLM({"hypothesize": ["[]"], "fix": [breaks], "reflect": ["r"]}), cfg,
                    auto_approve=True, install_deps=False)
    final = g.invoke({"source": str(SHOP)}, {"configurable": {"thread_id": "breaks"}, "recursion_limit": 80})
    assert final["status"] == "gave_up"
    assert not final.get("checkpoints")
    assert "Regression" in final["attempts"][0]["details"]   # it broke a passing test, so it was not kept
