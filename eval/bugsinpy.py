"""Turn real bugs from BugsInPy (https://github.com/soarsmu/BugsInPy) into evaluation cases.

BugsInPy collects bugs that were fixed in real open-source Python projects. For each bug
it records the buggy commit, the developers' fix and the test that exposed it.

    git clone https://github.com/soarsmu/BugsInPy
    python eval/bugsinpy.py --bugsinpy BugsInPy --projects thefuck tqdm --out eval/cases/bugsinpy

For every bug this script
  1. exports the whole project at the buggy commit (the full source tree, not a snippet),
     with the bug-revealing test file taken from the fixed commit (as BugsInPy itself does),
  2. records where the developers changed the code (ground truth for "did it find the bug?"),
  3. checks the bug reproduces on this Python: the failing test fails on the buggy code and
     passes once the developers' fix is applied. Bugs that don't reproduce are skipped.

Each case is a folder <project>-<n>/ plus <project>-<n>.json with the metadata:
    {"project", "bug", "url", "buggy_commit", "test_paths", "failing_tests", "fix": {file: [lines]}}
Old projects' full suites often don't run on a modern Python, so a case runs only the test
file(s) BugsInPy names for the bug (CG_TEST_PATHS); the agent still sees the full source.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# Packages the projects' tests import (installed once with --install-deps). Pinned
# requirement files from 2019-2020 don't install on a modern Python, so these are unpinned.
PROJECT_DEPS = {
    "thefuck": ["six", "decorator", "psutil", "colorama", "pyte", "mock", "pytest-mock"],
    "tqdm": ["nose"],
    "PySnooper": ["python-toolbox"],
    "cookiecutter": ["jinja2", "binaryornot", "click", "poyo", "jinja2-time", "pytest-mock", "freezegun",
                     "requests", "python-slugify"],
    "httpie": ["requests", "pygments", "pytest-httpbin"],
}


def sh(cmd, cwd=None, timeout=300, stdin=None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, input=stdin,
                          errors="replace")


def read_info(path: Path) -> dict:
    return dict(re.findall(r'^(\w+)="([^"]*)"', path.read_text(), re.MULTILINE))


def failing_tests(run_test: str) -> list[str]:
    """pytest node ids from run_test.sh (pytest or unittest style)."""
    out = []
    for line in run_test.splitlines():
        line = line.strip()
        m = re.search(r"pytest\s+(.+)$", line)
        if m:
            out += [t for t in m.group(1).split() if not t.startswith("-")]
            continue
        m = re.search(r"unittest\s+(?:-q\s+)?([\w.]+)$", line)
        if m:   # tests.test_x.TestCase.test_y -> tests/test_x.py::TestCase::test_y
            parts = m.group(1).split(".")
            i = next((k for k, p in enumerate(parts) if p[:1].isupper()), len(parts) - 1)
            out.append("/".join(parts[:i]) + ".py::" + "::".join(parts[i:]))
    return out


def fix_locations(patch: str) -> dict[str, list[int]]:
    """Source lines the developers changed, as line numbers in the BUGGY file."""
    locs: dict[str, list[int]] = {}
    file, old = None, 0
    for line in patch.splitlines():
        if line.startswith("--- a/"):
            file = line[6:].strip()
        elif line.startswith("--- "):
            file = None
        elif line.startswith("@@") and file:
            old = int(re.match(r"@@ -(\d+)", line).group(1))
        elif file and line.startswith("-") and not line.startswith("---"):
            locs.setdefault(file, []).append(old)
            old += 1
        elif file and line.startswith("+") and not line.startswith("+++"):
            locs.setdefault(file, []).append(max(old - 1, 1))   # pure insertion: the line before it
        elif file and line.startswith(" "):
            old += 1
    is_test = re.compile(r"(^|/)(tests?/|test_[^/]*\.py$|[^/]*_test\.py$|conftest\.py$)")
    return {f: sorted(set(ls)) for f, ls in locs.items() if f.endswith(".py") and not is_test.search(f)}


def run_pytest(repo: Path, nodeids: list[str], python: str) -> dict[str, str]:
    repo = repo.resolve()   # macOS temp dirs are symlinks (/var -> /private/var); --rootdir needs the real path
    report = repo / ".bip_report.json"
    # --rootdir/--confcutdir: when cases live inside this repo, pytest would otherwise use
    # CodeGuardian's own pytest.ini and report node ids relative to it, so none would match.
    sh([python, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--json-report", f"--json-report-file={report}",
        "--timeout=60", "-o", "addopts=", f"--rootdir={repo}", f"--confcutdir={repo}", *nodeids],
       cwd=repo, timeout=600)
    if not report.exists():
        return {}
    data = json.loads(report.read_text())
    report.unlink()
    return {t["nodeid"]: t["outcome"] for t in data.get("tests", [])}


def build_case(bip: Path, clones: Path, project: str, bug: str, out: Path, python: str) -> tuple[bool, str]:
    bdir = bip / "projects" / project / "bugs" / bug
    info = read_info(bdir / "bug.info")
    url = read_info(bip / "projects" / project / "project.info")["github_url"].rstrip("/")
    clone = clones / project
    if not clone.exists():
        res = sh(["git", "clone", "-q", url, str(clone)], timeout=900)
        if res.returncode:
            return False, f"clone failed: {res.stderr[-200:]}"
    case = out / f"{project}-{bug}"
    if case.exists():
        shutil.rmtree(case)
    case.mkdir(parents=True)
    arch = subprocess.run(["git", "archive", info["buggy_commit_id"]], cwd=clone, capture_output=True)
    if arch.returncode:
        return False, "buggy commit not found"
    subprocess.run(["tar", "-x", "-C", str(case)], input=arch.stdout, check=True)

    # like BugsInPy's own checkout: the bug-revealing test comes from the fixed commit
    for test_file in info.get("test_file", "").replace(";", " ").split():
        shown = subprocess.run(["git", "show", f"{info['fixed_commit_id']}:{test_file}"], cwd=clone,
                               capture_output=True)
        if shown.returncode == 0:
            (case / test_file).parent.mkdir(parents=True, exist_ok=True)
            (case / test_file).write_bytes(shown.stdout)
    targets = failing_tests((bdir / "run_test.sh").read_text())
    test_paths = sorted({t.split("::")[0] for t in targets} | set(info.get("test_file", "").replace(";", " ").split()))
    test_paths = [p for p in test_paths if (case / p).exists()]
    patch = (bdir / "bug_patch.txt").read_text()
    fix = fix_locations(patch)
    if not targets or not test_paths or not fix:
        shutil.rmtree(case)
        return False, "no failing test, test file or source change recorded"

    before = run_pytest(case, test_paths, python)
    # run_test.sh names test functions; parametrized ones report as name[params]
    def expand(t):
        return [n for n in before if n == t or n.startswith(t + "[") or n.startswith(t + "::")]
    fails_before = [n for t in targets for n in expand(t) if before.get(n) == "failed"]
    with tempfile.TemporaryDirectory() as tmp:
        fixed = Path(tmp) / "fixed"
        shutil.copytree(case, fixed)
        applied = sh(["git", "apply", "--whitespace=nowarn", "-"], cwd=fixed, stdin=patch)
        if applied.returncode:
            applied = sh(["patch", "-p1", "-s"], cwd=fixed, stdin=patch)
        if applied.returncode:
            shutil.rmtree(case)
            return False, "developer fix does not apply"
        after = run_pytest(fixed, test_paths, python)
    reproduces = [t for t in fails_before if after.get(t) == "passed"]
    if not reproduces:
        shutil.rmtree(case)
        why = "failing test does not fail on this Python" if not fails_before else "fix does not make it pass here"
        return False, why
    others_failing = [t for t, o in before.items() if o == "failed" and t not in reproduces]
    meta = {"project": project, "bug": int(bug), "url": url, "buggy_commit": info["buggy_commit_id"],
            "test_paths": test_paths, "failing_tests": reproduces, "other_failing_tests": others_failing,
            "fix": fix, "source_files": sum(1 for _ in case.rglob("*.py")),
            "source_lines": sum(len(p.read_text(errors="replace").splitlines()) for p in case.rglob("*.py"))}
    (out / f"{project}-{bug}.json").write_text(json.dumps(meta, indent=2))
    return True, f"{len(reproduces)} failing test(s), {meta['source_files']} .py files, fix in {', '.join(fix)}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--bugsinpy", required=True, help="path to a BugsInPy clone")
    ap.add_argument("--projects", nargs="+", default=["thefuck", "tqdm", "PySnooper", "cookiecutter"],
                    help="project names, optionally with bugs: thefuck:1-10 tqdm:3,5")
    ap.add_argument("--out", default="eval/cases/bugsinpy")
    ap.add_argument("--clones", default=str(Path(tempfile.gettempdir()) / "bugsinpy_clones"))
    ap.add_argument("--install-deps", action="store_true", help="pip install the packages the projects' tests need")
    args = ap.parse_args(argv)
    # absolute paths: pytest runs inside each case folder and must write its report where we read it
    bip, out, clones = (Path(args.bugsinpy).resolve(), Path(args.out).resolve(), Path(args.clones).resolve())
    out.mkdir(parents=True, exist_ok=True)
    clones.mkdir(parents=True, exist_ok=True)
    kept = 0
    for spec in args.projects:
        project, _, which = spec.partition(":")
        all_bugs = sorted((p.name for p in (bip / "projects" / project / "bugs").iterdir()), key=int)
        if which:
            wanted = set()
            for part in which.split(","):
                a, _, b = part.partition("-")
                wanted |= {str(i) for i in range(int(a), int(b or a) + 1)}
            all_bugs = [b for b in all_bugs if b in wanted]
        if args.install_deps and PROJECT_DEPS.get(project):
            sh([sys.executable, "-m", "pip", "install", "-q", *PROJECT_DEPS[project]], timeout=900)
        for bug in all_bugs:
            try:
                ok, msg = build_case(bip, clones, project, bug, out, sys.executable)
            except (subprocess.TimeoutExpired, OSError, KeyError, ValueError) as e:
                ok, msg = False, f"{type(e).__name__}: {e}"
            kept += ok
            print(f"{'KEEP' if ok else 'skip'}  {project}-{bug}: {msg}", flush=True)
    print(f"\n{kept} real bugs ready in {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
