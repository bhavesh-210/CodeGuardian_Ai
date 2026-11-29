"""Feature 16 - Fix impact analysis (differential testing).

After a fix passes, every changed top-level function is run in its original
version and its fixed version on hundreds of generated inputs. The outputs are
compared, so the report can say exactly where behaviour changed, for example:
"Behaviour changed on 3 of 300 inputs; identical on the other 297."

General coding agents stop at "tests pass". This proves how far the fix reaches.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

from .inspector import is_test_file
from .sandbox import Sandbox

RUNNER = Path(__file__).with_name("impact_runner.py")


def _top_level_funcs(path: Path) -> dict[str, str]:
    try:
        src = path.read_text()
        tree = ast.parse(src)
    except (OSError, SyntaxError):
        return {}
    out = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out[node.name] = ast.get_source_segment(src, node) or ""
    return out


def changed_functions(sb: Sandbox, files: list[str]) -> list[tuple[str, str]]:
    """(relfile, func) for top-level functions whose source differs from the baseline."""
    pairs = []
    for rel in files:
        if not rel.endswith(".py") or is_test_file(rel):
            continue
        before = _top_level_funcs(sb.baseline / rel)
        after = _top_level_funcs(sb.repo / rel)
        for name, src in after.items():
            if name in before and before[name] != src:
                pairs.append((rel, name))
    return pairs


def analyze(sb: Sandbox, files: list[str], samples: int = 300, timeout: int = 180) -> list[dict]:
    work = sb.root / "impact"
    work.mkdir(exist_ok=True)
    results = []
    for rel, func in changed_functions(sb, files):
        tag = f"{rel.replace('/', '_')}_{func}"
        inp, a_out, b_out = work / f"{tag}.pkl", work / f"{tag}_before.json", work / f"{tag}_after.json"
        g = sb.exec([str(RUNNER), "gen", str(sb.baseline), rel, func, str(samples), str(inp)],
                cwd=sb.baseline, timeout=timeout)
        if not inp.exists():
            results.append({"file": rel, "function": func, "status": "skipped",
                            "note": "could not generate inputs: " + g.output[-300:]})
            continue
        sb.exec([str(RUNNER), "exec", str(sb.baseline), rel, func, str(inp), str(a_out)], cwd=sb.baseline, timeout=timeout)
        sb.exec([str(RUNNER), "exec", str(sb.repo), rel, func, str(inp), str(b_out)], cwd=sb.repo, timeout=timeout)
        if not (a_out.exists() and b_out.exists()):
            results.append({"file": rel, "function": func, "status": "skipped", "note": "execution failed"})
            continue
        before = json.loads(a_out.read_text())
        after = json.loads(b_out.read_text())
        keep = [i for i, (x, y) in enumerate(zip(before["results"], after["results"], strict=False))
                if x != "SKIPPED" and y != "SKIPPED"]
        rb = [before["results"][i] for i in keep]
        ra = [after["results"][i] for i in keep]
        inputs = [before["inputs"][i] for i in keep]

        def bad(x: str) -> bool:
            return x.startswith("EXC:") or x == "TIMEOUT"

        both_error = sum(1 for x, y in zip(rb, ra, strict=False) if bad(x) and x == y)
        changed = [(inputs[i], rb[i], ra[i]) for i in range(len(rb)) if rb[i] != ra[i]]
        crashes_fixed = [c for c in changed if bad(c[1]) and not bad(c[2])]
        new_crashes = [c for c in changed if not bad(c[1]) and bad(c[2])]
        outputs_changed = [c for c in changed if not bad(c[1]) and not bad(c[2])]
        meaningful = len(rb) - both_error
        previously_ok = sum(1 for x in rb if not bad(x))
        # most informative examples first: changed outputs, then new crashes, then fixed crashes
        ordered = outputs_changed + new_crashes + crashes_fixed
        results.append({
            "file": rel, "function": func, "status": "ok",
            "inputs_tried": len(rb),
            "meaningful_inputs": meaningful,
            "previously_ok": previously_ok,
            "changed": len(changed),
            "unchanged": meaningful - len(changed),
            "crashes_fixed": len(crashes_fixed),
            "outputs_changed": len(outputs_changed),
            "new_crashes": len(new_crashes),
            "examples": [{"input": i, "before": b, "after": a} for i, b, a in ordered[:5]],
        })
    return results


def summarize(impact: list[dict]) -> str:
    lines = []
    for r in impact:
        if r["status"] != "ok":
            lines.append(f"- `{r['function']}` ({r['file']}): skipped, {r.get('note', '')[:120]}")
            continue
        lines.append(f"- `{r['function']}` ({r['file']}): {r['meaningful_inputs']} generated inputs compared. "
                     f"Identical on {r['unchanged']}; output changed on {r['outputs_changed']} of "
                     f"{r['previously_ok']} inputs that worked before; crashes fixed on {r['crashes_fixed']}; "
                     f"new crashes on {r['new_crashes']}.")
        for ex in r["examples"][:3]:
            lines.append(f"    - {ex['input']}: before {ex['before']} -> after {ex['after']}")
    return "\n".join(lines) if lines else "- No top-level functions changed, so nothing to compare."
