"""Static checks: count ruff errors in a set of files (before vs after a patch)."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from .sandbox import run

# Real bugs only (the set GitHub's Python CI template uses): syntax errors, undefined names,
# invalid comparisons. Style issues such as unused imports never block a fix.
RUFF_SELECT = "E9,F63,F7,F82"


def ruff_available() -> bool:
    return shutil.which("ruff") is not None or run([sys.executable, "-m", "ruff", "--version"], ".", 30).returncode == 0


def ruff_error_count(root: Path, files: list[str]) -> int:
    files = [f for f in files if f.endswith(".py") and (root / f).exists()]
    if not files or not ruff_available():
        return 0
    res = run([sys.executable, "-m", "ruff", "check", "--select", RUFF_SELECT, "--output-format", "json",
               "--no-cache", *files], cwd=root, timeout=60)
    try:
        return len(json.loads(res.stdout or "[]"))
    except json.JSONDecodeError:
        return 0
