"""The real-bug case builder: reading BugsInPy's test commands and the developers' fix."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("bugsinpy", Path(__file__).resolve().parents[1] / "eval" / "bugsinpy.py")
bugsinpy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bugsinpy)


def test_failing_tests_from_pytest_and_unittest_commands():
    script = ("python3 -m pytest tests/rules/test_pip.py::test_get_new_command\n"
              "python -m unittest -q tests.test_utils.TestUtils.test_wrap\n")
    assert bugsinpy.failing_tests(script) == ["tests/rules/test_pip.py::test_get_new_command",
                                              "tests/test_utils.py::TestUtils::test_wrap"]


def test_fix_locations_are_lines_in_the_buggy_file_and_skip_tests():
    patch = """diff --git a/pkg/mod.py b/pkg/mod.py
--- a/pkg/mod.py
+++ b/pkg/mod.py
@@ -10,4 +10,4 @@ def f():
     a = 1
-    b = 2
+    b = 3
     return a
diff --git a/tests/test_mod.py b/tests/test_mod.py
--- a/tests/test_mod.py
+++ b/tests/test_mod.py
@@ -1,1 +1,2 @@
 x = 1
+y = 2
"""
    assert bugsinpy.fix_locations(patch) == {"pkg/mod.py": [11]}
