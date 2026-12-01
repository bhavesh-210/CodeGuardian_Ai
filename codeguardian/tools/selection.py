"""Test selection for large projects.

Running the whole suite for every candidate fix, every attempt and every mutant is
what makes a big repository slow. While the agent is *searching*, it only needs the
tests that can see the change: the failing tests' own files plus every test file
that imports a module the patch touches. The full suite still runs once on the
chosen fix (apply_and_test), so the final verdict is never based on a subset.
"""
from __future__ import annotations

import re
from pathlib import Path


def _module_names(rel: str) -> set[str]:
    """Names a test could import a source file by: 'pkg/sub/mod.py' -> {'mod', 'pkg.sub.mod', 'sub.mod'}."""
    p = Path(rel)
    parts = list(p.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    if parts and parts[0] in ("src", "lib"):
        parts = parts[1:]
    names = {".".join(parts[i:]) for i in range(len(parts))} if parts else set()
    return {n for n in names if n}


def focus_tests(repo: Path, all_tests: list[str], targets: list[str], changed: list[str]) -> list[str]:
    """Test files (as pytest node ids) that matter for this change, sorted."""
    test_files = sorted({t.split("::", 1)[0] for t in all_tests})
    keep = {t.split("::", 1)[0] for t in targets}
    names = set()
    for rel in changed:
        names |= _module_names(rel)
    if names:
        pattern = re.compile(r"^\s*(?:from|import)\s+[\w.]*\b(?:" + "|".join(re.escape(n) for n in names)
                             + r")\b", re.MULTILINE)
        for tf in test_files:
            if tf in keep:
                continue
            try:
                text = (repo / tf).read_text(errors="replace")
            except OSError:
                continue
            if pattern.search(text):
                keep.add(tf)
    return sorted(keep)


def is_large(total_tests: int, threshold: int) -> bool:
    return threshold > 0 and total_tests > threshold
