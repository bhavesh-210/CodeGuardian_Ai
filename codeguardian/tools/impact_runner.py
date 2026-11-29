"""Helper script for impact analysis. Runs in a separate process (one per code version).

    python impact_runner.py gen  <root> <relfile> <func> <n> <out.pkl>
    python impact_runner.py exec <root> <relfile> <func> <in.pkl> <out.json>

`gen` draws n deterministic inputs with Hypothesis from the function's type hints.
`exec` calls the function on each input and records repr(result) or the exception type.
"""
import copy
import importlib
import importlib.util
import inspect
import json
import pickle
import signal
import sys
import typing
import warnings
from pathlib import Path

CALL_TIMEOUT = 1  # seconds per call; buggy code may loop forever
MAX_TIMEOUTS = 3  # after this many hangs, skip the remaining inputs


def load_func(root: str, relfile: str, func: str):
    sys.path.insert(0, root)
    mod_name = relfile[:-3].replace("/", ".").replace("\\", ".")
    if mod_name.endswith(".__init__"):
        mod_name = mod_name[: -len(".__init__")]
    try:
        mod = importlib.import_module(mod_name)
    except Exception:
        spec = importlib.util.spec_from_file_location("cg_target", str(Path(root) / relfile))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    obj = mod
    for part in func.split("."):
        obj = getattr(obj, part)
    return obj


def module_constants(root: str, relfile: str):
    """Small int and str literals in the module (e.g. thresholds, dict keys)."""
    import ast

    ints, strs = set(), set()
    try:
        tree = ast.parse((Path(root) / relfile).read_text())
    except (OSError, SyntaxError):
        return ints, strs
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant):
            v = node.value
            if isinstance(v, bool):
                continue
            if isinstance(v, int) and abs(v) <= 10_000:
                ints.add(v)
            elif isinstance(v, str) and 0 < len(v) <= 20 and "\n" not in v and " " not in v:
                strs.add(v)
    return set(sorted(ints)[:40]), set(sorted(strs)[:40])


def gen(root, relfile, func, n, out):
    from hypothesis import HealthCheck, given, settings
    from hypothesis import strategies as st

    warnings.simplefilter("ignore")
    fn = load_func(root, relfile, func)
    sig = inspect.signature(fn)
    try:
        hints = typing.get_type_hints(fn)
    except Exception:
        hints = {}
    # Bugs hide at boundaries, so also try the constants written in the module and their neighbours.
    ints, strs = module_constants(root, relfile)
    edge_ints = sorted({v + d for v in ints | {0} for d in (-1, 0, 1)})
    int_strat = st.one_of(st.integers(-20, 100), st.sampled_from(edge_ints)) if edge_ints else st.integers(-20, 100)
    str_strat = st.one_of(st.text(max_size=6), st.sampled_from(sorted(strs))) if strs else st.text(max_size=6)
    fallback = st.one_of(
        int_strat,
        st.lists(int_strat, max_size=8),
        str_strat,
        st.none(),
    )
    strategies = {}
    for name, p in sig.parameters.items():
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        hint = hints.get(name)
        if hint is int:
            strategies[name] = int_strat
        elif hint is str:
            strategies[name] = str_strat
        elif hint is not None:
            try:
                strategies[name] = st.from_type(hint)
            except Exception:
                strategies[name] = fallback
        else:
            strategies[name] = fallback

    collected = []

    @settings(max_examples=int(n), derandomize=True, database=None, deadline=None,
              suppress_health_check=list(HealthCheck))
    @given(st.fixed_dictionaries(strategies))
    def collect(kwargs):
        try:
            pickle.dumps(kwargs)
            collected.append(kwargs)
        except Exception:
            pass

    collect()
    # de-duplicate while keeping order
    seen, uniq = set(), []
    for kw in collected:
        key = repr(kw)
        if key not in seen:
            seen.add(key)
            uniq.append(kw)
    with open(out, "wb") as fh:
        pickle.dump({"inputs": uniq, "typed": bool(hints)}, fh)


class _Timeout(Exception):
    pass


def _alarm(signum, frame):
    raise _Timeout()


def execute(root, relfile, func, inp, out):
    warnings.simplefilter("ignore")
    fn = load_func(root, relfile, func)
    with open(inp, "rb") as fh:
        inputs = pickle.load(fh)["inputs"]
    has_alarm = hasattr(signal, "SIGALRM")
    if has_alarm:
        signal.signal(signal.SIGALRM, _alarm)
    results = []
    timeouts = 0
    for kw in inputs:
        if timeouts >= MAX_TIMEOUTS:
            results.append("SKIPPED")  # code hangs a lot; don't spend minutes proving it
            continue
        try:
            if has_alarm:
                signal.alarm(CALL_TIMEOUT)
            value = fn(**copy.deepcopy(kw))
            results.append("OK:" + repr(value)[:300])
        except _Timeout:
            timeouts += 1
            results.append("TIMEOUT")
        except Exception as e:  # noqa: BLE001
            results.append("EXC:" + type(e).__name__)
        finally:
            if has_alarm:
                signal.alarm(0)
    with open(out, "w") as fh:
        json.dump({"results": results, "inputs": [repr(kw)[:200] for kw in inputs]}, fh)


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "gen":
        gen(*sys.argv[2:7])
    elif mode == "exec":
        execute(*sys.argv[2:7])
