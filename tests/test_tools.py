"""Unit tests for the individual tools."""
import textwrap

import pytest

from codeguardian.tools.guardrails import post_test_check, pre_test_check
from codeguardian.tools.localize import ochiai
from codeguardian.tools.patcher import PatchError, apply_edits, diff_hash, parse_edits
from codeguardian.tools.sandbox import create_sandbox
from codeguardian.tools.flaky import detect_flaky
from codeguardian.tools.test_runner import run_tests


# ---------------------------------------------------------------- patcher
def test_parse_and_apply_exact(tmp_path):
    (tmp_path / "m.py").write_text("def f(x):\n    return x + 1\n")
    text = "FILE: m.py\n<<<<<<< SEARCH\n    return x + 1\n=======\n    return x + 2\n>>>>>>> REPLACE\n"
    edits = parse_edits(text)
    assert len(edits) == 1
    apply_edits(tmp_path, edits)
    assert "x + 2" in (tmp_path / "m.py").read_text()


def test_apply_loose_indentation(tmp_path):
    (tmp_path / "m.py").write_text("class A:\n    def f(self):\n        return 1\n")
    # model forgot the indentation
    text = "FILE: m.py\n<<<<<<< SEARCH\nreturn 1\n=======\nreturn 2\n>>>>>>> REPLACE"
    apply_edits(tmp_path, parse_edits(text))
    assert "        return 2\n" in (tmp_path / "m.py").read_text()


def test_apply_rejects_ambiguous_and_missing(tmp_path):
    (tmp_path / "m.py").write_text("a = 1\na = 1\n")
    with pytest.raises(PatchError, match="appears 2 times"):
        apply_edits(tmp_path, parse_edits("FILE: m.py\n<<<<<<< SEARCH\na = 1\n=======\na = 2\n>>>>>>> REPLACE"))
    with pytest.raises(PatchError, match="not found"):
        apply_edits(tmp_path, parse_edits("FILE: m.py\n<<<<<<< SEARCH\nb = 9\n=======\nb = 2\n>>>>>>> REPLACE"))
    with pytest.raises(PatchError, match="no valid"):
        apply_edits(tmp_path, parse_edits("I think the bug is on line 3."))


def test_apply_blocks_paths_outside_project(tmp_path):
    with pytest.raises(PatchError, match="outside"):
        apply_edits(tmp_path, parse_edits("FILE: ../evil.py\n<<<<<<< SEARCH\n=======\nx=1\n>>>>>>> REPLACE"))


def test_diff_hash_ignores_whitespace():
    a = "--- a/m.py\n+++ b/m.py\n@@ -1 +1 @@\n-x=1\n+x = 2\n"
    b = "--- a/m.py\n+++ b/m.py\n@@ -3 +3 @@\n-x = 1\n+x=2\n"
    assert diff_hash(a) == diff_hash(b)


# ---------------------------------------------------------------- ochiai
def test_ochiai_formula():
    assert ochiai(2, 0, 2) == 1.0                       # only failing tests run it
    assert ochiai(0, 5, 2) == 0.0                       # never run by a failing test
    assert round(ochiai(1, 3, 2), 3) == round(1 / (2 ** 0.5 * 2), 3)


# ---------------------------------------------------------------- guardrails
def test_guardrails_block_test_edits_skips_repeats_and_size():
    diff = "--- a/tests/test_a.py\n+++ b/tests/test_a.py\n+    pytest.skip('later')\n"
    v = pre_test_check(diff, ["tests/test_a.py"], ["h1"], "h1", max_diff_lines=60)
    text = " ".join(v.reasons)
    assert not v.ok
    assert "read-only" in text and "skip" in text and "already tried" in text
    big = "\n".join(f"+line {i}" for i in range(100))
    assert not pre_test_check(big, ["src/a.py"], [], "h2", max_diff_lines=60).ok


def test_guardrails_hardcoding_warning():
    diff = "+    if name == 'banana-split':\n+        return 42\n"
    v = pre_test_check(diff, ["src/a.py"], [], "h", 60, failing_literals={"'banana-split'"})
    assert v.ok and v.warnings


def test_post_check_catches_regressions():
    v = post_test_check(["t1", "t2"], ["t3"], now_passed=["t1", "t3"], now_failed=["t2"],
                        collection_error="", ruff_before=0, ruff_after=0)
    assert not v.ok and "Regression" in v.reasons[0]
    v2 = post_test_check(["t1"], ["t3"], ["t1", "t3"], [], "", 0, 1)
    assert not v2.ok and "lint" in v2.reasons[0]


# ---------------------------------------------------------------- flaky + runner
def test_flaky_detector(tmp_path):
    proj = tmp_path / "proj"
    (proj / "tests").mkdir(parents=True)
    counter = tmp_path / "counter.txt"
    (proj / "tests" / "test_f.py").write_text(textwrap.dedent(f"""
        from pathlib import Path
        C = Path(r"{counter}")

        def test_flaky():
            n = int(C.read_text()) if C.exists() else 0
            C.write_text(str(n + 1))
            assert n % 2 == 1          # fails on the 1st run, passes on the 2nd

        def test_real_bug():
            assert 1 + 1 == 3
    """))
    sb = create_sandbox(str(proj), str(tmp_path / "runs"), install_deps=False)
    res = run_tests(sb)
    assert set(res.failed) == {"tests/test_f.py::test_flaky", "tests/test_f.py::test_real_bug"}
    assert res.failures[0].exc_type == "AssertionError"
    flaky = detect_flaky(sb, res.failed, reruns=2)
    assert list(flaky) == ["tests/test_f.py::test_flaky"]


def test_sandbox_never_touches_original(tmp_path):
    proj = tmp_path / "p"
    proj.mkdir()
    (proj / "a.py").write_text("x = 1\n")
    sb = create_sandbox(str(proj), str(tmp_path / "runs"), install_deps=False)
    (sb.repo / "a.py").write_text("x = 2\n")
    assert (proj / "a.py").read_text() == "x = 1\n"
    assert not (proj / ".git").exists()
    assert sb.git("branch", "--show-current").stdout.strip().startswith("codeguardian/fix-")
