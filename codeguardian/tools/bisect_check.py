"""Helper for `git bisect run` (used by origin.py).

    python bisect_check.py <tests_snapshot_dir> <nodeid> <timeout>

Copies today's test files over the checked-out commit (older commits may not
have the test yet), runs the one failing test, then restores the worktree.
Exit codes follow git bisect: 0 = good, 1 = bad, 125 = cannot test this commit.
"""
import shutil
import subprocess
import sys
from pathlib import Path


def main():
    snapshot, nodeid, timeout = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
    for f in snapshot.rglob("*"):
        if f.is_file():
            dest = Path(f.relative_to(snapshot))
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(f, dest)
    try:
        here = Path.cwd()
        p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--rootdir={here}",
                            f"--confcutdir={here}", nodeid],
                           capture_output=True, text=True, timeout=timeout)
        code = p.returncode
    except subprocess.TimeoutExpired:
        code = 1  # hanging counts as bad
    finally:
        subprocess.run(["git", "checkout", "-q", "--", "."], capture_output=True)
        subprocess.run(["git", "clean", "-q", "-fd"], capture_output=True)
    if code == 0:
        sys.exit(0)
    if code in (1,):
        sys.exit(1)
    sys.exit(125)  # collection error / no tests: skip this commit


if __name__ == "__main__":
    main()
