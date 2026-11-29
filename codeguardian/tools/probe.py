"""Feature 9 (investigate step) - run small evidence-gathering scripts in the sandbox.

For each root-cause hypothesis the LLM writes a short Python probe, e.g. calling the
suspect function with the failing input and printing intermediate values. The probe
runs in the sandbox with a timeout; its output is evidence that confirms or rejects
the hypothesis before any fix is written.
"""
from __future__ import annotations

import re
from pathlib import Path

from .sandbox import Sandbox, reset_to_clean

MAX_OUTPUT = 1500


def extract_code(text: str) -> str:
    m = re.search(r"```(?:python)?\s*\n(.*?)```", text, re.DOTALL)
    return (m.group(1) if m else text).strip()


def run_probe(sb: Sandbox, code: str, name: str, timeout: int = 15) -> str:
    """Run one probe script from the repo root and return its (trimmed) output."""
    probe_dir = sb.repo / ".codeguardian"
    probe_dir.mkdir(exist_ok=True)
    path = probe_dir / f"probe_{name}.py"
    header = "import sys, os\nsys.path.insert(0, os.getcwd())\n"
    path.write_text(header + code + "\n")
    res = sb.exec([str(path)], cwd=sb.repo, timeout=timeout)
    out = res.output.strip()
    if res.timed_out:
        out += "\n[probe timed out - possible infinite loop]"
    # probes must not leave changes behind
    reset_to_clean(sb)
    return out[-MAX_OUTPUT:] if out else "(no output)"


def run_probes(sb: Sandbox, probes: list[dict], timeout: int = 15) -> list[dict]:
    """probes: [{"hypothesis": i, "code": "..."}] -> adds "output" to each."""
    results = []
    for i, p in enumerate(probes[:3]):
        code = extract_code(p.get("code", ""))
        if not code:
            continue
        results.append({**p, "code": code, "output": run_probe(sb, code, str(i), timeout)})
    return results


def probe_file_path(sb: Sandbox, name: str) -> Path:
    return sb.repo / ".codeguardian" / f"probe_{name}.py"
