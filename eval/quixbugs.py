"""Turn QuixBugs (https://github.com/jkoppel/QuixBugs) into one small pytest project per bug.

    git clone https://github.com/jkoppel/QuixBugs
    python eval/quixbugs.py --quixbugs QuixBugs --out eval/cases/quixbugs

Each case folder looks like:
    conftest.py                 (adds the --correct option the tests expect)
    node.py                     (helper used by the graph tests)
    json_testcases/<name>.json
    python_programs/<name>.py   (the buggy program - the only thing the agent may edit)
    tests/load_testdata.py
    tests/test_<name>.py
"""
from __future__ import annotations

import argparse
import shutil
from pathlib import Path


def build_case(qb: Path, name: str, out: Path) -> Path | None:
    prog = qb / "python_programs" / f"{name}.py"
    test = qb / "python_testcases" / f"test_{name}.py"
    if not prog.exists() or not test.exists():
        return None
    case = out / name
    if case.exists():
        shutil.rmtree(case)
    (case / "python_programs").mkdir(parents=True)
    (case / "tests").mkdir()
    shutil.copy(prog, case / "python_programs" / prog.name)
    (case / "python_programs" / "__init__.py").write_text("")
    shutil.copy(test, case / "tests" / test.name)
    shutil.copy(qb / "python_testcases" / "load_testdata.py", case / "tests" / "load_testdata.py")
    shutil.copy(qb / "conftest.py", case / "conftest.py")
    # graph/linked-list tests import a Node helper
    if (qb / "python_testcases" / "node.py").exists():
        shutil.copy(qb / "python_testcases" / "node.py", case / "tests" / "node.py")
    if (qb / "python_programs" / "node.py").exists():
        shutil.copy(qb / "python_programs" / "node.py", case / "python_programs" / "node.py")
    data = qb / "json_testcases" / f"{name}.json"
    if data.exists():
        (case / "json_testcases").mkdir()
        shutil.copy(data, case / "json_testcases" / data.name)
    # the reference fix, kept OUTSIDE the case folder so the agent cannot see it
    ref = qb / "correct_python_programs" / f"{name}.py"
    if ref.exists():
        (out / "_reference").mkdir(exist_ok=True)
        shutil.copy(ref, out / "_reference" / f"{name}.py")
    return case


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--quixbugs", required=True, help="path to a QuixBugs clone")
    ap.add_argument("--out", default="eval/cases/quixbugs")
    ap.add_argument("--only", nargs="*", help="program names to include (default: all)")
    args = ap.parse_args(argv)
    qb, out = Path(args.quixbugs), Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    names = args.only or sorted(p.stem for p in (qb / "python_programs").glob("*.py")
                                if not p.stem.endswith("_test") and p.stem != "node")
    built = [n for n in names if build_case(qb, n, out)]
    print(f"Built {len(built)} QuixBugs cases in {out}")


if __name__ == "__main__":
    main()
