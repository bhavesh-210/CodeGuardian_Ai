"""Offline demo for examples/shop: a scripted LLM that replays realistic answers.

Lets you show the whole pipeline (a cheating candidate rejected, sandbox probes, best-of-N,
regression test, mutation check) with no API key and no internet. Used by the web app's
"Online shop" example and `codeguardian examples/shop --demo`. Real runs use
codeguardian.llm.get_llm().
"""
import json

from .llm import ScriptedLLM

CHEAT = """ROOT CAUSE: the tests expect the wrong value.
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

HYPS = json.dumps([
    {"cause": "bulk_discount compares qty > BULK_THRESHOLD, so exactly 10 items gets no discount",
     "evidence": "assert 0.0 == 0.1 in test_bulk_discount_at_threshold", "location": "shop/pricing.py:9"},
    {"cause": "get_stock indexes STOCK directly and raises KeyError for unknown items",
     "evidence": "KeyError: 'banana'", "location": "shop/inventory.py:8"},
])

PROBES = json.dumps([
    {"hypothesis": 0, "code": "from shop.pricing import bulk_discount\n"
                              "for q in (9, 10, 11):\n    print(f'bulk_discount({q}) =', bulk_discount(q))"},
    {"hypothesis": 1, "code": "from shop.inventory import get_stock\ntry:\n    print(get_stock('banana'))\n"
                              "except KeyError as e:\n    print('KeyError', e)"},
])

VERDICTS = json.dumps([
    {"hypothesis": 0, "verdict": "confirmed", "why": "bulk_discount(10) printed 0.0 while 11 printed 0.1"},
    {"hypothesis": 1, "verdict": "confirmed", "why": "get_stock('banana') raised KeyError"},
])

DIAGNOSE = json.dumps([
    {"title": "Bulk discount skips orders of exactly 10 items", "file": "shop/pricing.py", "line": 9,
     "cause": "bulk_discount compares qty > BULK_THRESHOLD, but the docstring and tests say the discount starts "
              "at the threshold, so qty == 10 gets 0% instead of 10%. Cart totals with 10 items are wrong too.",
     "tests": ["tests/test_shop.py::test_bulk_discount_at_threshold",
               "tests/test_shop.py::test_cart_total_with_bulk_line"]},
    {"title": "Unknown items crash stock lookup", "file": "shop/inventory.py", "line": 8,
     "cause": "get_stock indexes STOCK[sku] directly, so an item that is not in stock raises KeyError instead of "
              "returning 0; can_ship calls it and crashes the same way.",
     "tests": ["tests/test_shop.py::test_stock_unknown_item_is_zero",
               "tests/test_shop.py::test_can_ship_unknown_item"]},
])

REPRO = '''```python
from shop.inventory import get_stock
from shop.pricing import bulk_discount


def test_codeguardian_discount_starts_exactly_at_threshold():
    assert bulk_discount(9) == 0.0
    assert bulk_discount(10) == 0.10


def test_codeguardian_unknown_item_has_no_stock():
    assert get_stock("kiwi") == 0
```'''

EXPLAIN = ("bulk_discount compared qty > BULK_THRESHOLD, so an order of exactly 10 items got no discount; "
           "get_stock indexed the STOCK dict directly and crashed with KeyError for unknown items. "
           "The fix uses >= for the threshold and STOCK.get(sku, 0).")


def make_demo_llm() -> ScriptedLLM:
    return ScriptedLLM({
        "hypothesize": [HYPS], "probe": [PROBES], "judge": [VERDICTS], "diagnose": [DIAGNOSE],
        # with best-of-N the two answers are candidates 1 and 2 of attempt 1;
        # with a single candidate, the cheat is rejected and attempt 2 gets the real fix
        "fix": [CHEAT, REAL_FIX],
        "reflect": ["The patch edited a test file, which is not allowed. Fix the comparison in pricing.py and "
                    "the dict lookup in inventory.py instead."],
        "repro": [REPRO], "explain": [EXPLAIN],
    })
