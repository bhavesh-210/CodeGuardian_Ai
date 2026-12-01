"""Helper for `git bisect run` (used by origin.py).

    python bisect_check.py <snapshot_dir> <nodeid> <timeout> <run_root> <target_python> <docker_image>

Copies today's test files over the checked-out commit (older commits may not
have the test yet), runs the one failing test, then restores the worktree.
Exit codes follow git bisect: 0 = good, 1 = bad, 125 = cannot test this commit.
"""
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from codeguardian.tools.sandbox import Sandbox  # noqa: E402
from codeguardian.tools.test_runner import run_tests  # noqa: E402


def main():
    snapshot, nodeid, timeout = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
    here = Path.cwd()
    sandbox = Sandbox("", Path(sys.argv[4]), here, here, "", sys.argv[5], "", sys.argv[6])
    for f in snapshot.rglob("*"):
        if f.is_file():
            dest = Path(f.relative_to(snapshot))
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(f, dest)
    try:
        result = run_tests(sandbox, nodeids=[nodeid], timeout_per_test=max(1, timeout - 5), suite_timeout=timeout)
    finally:
        subprocess.run(["git", "checkout", "-q", "--", "."], capture_output=True)
        subprocess.run(["git", "clean", "-q", "-fd"], capture_output=True)
    if result.complete and nodeid in result.successful:
        sys.exit(0)
    if result.complete and nodeid in result.failed:
        sys.exit(1)
    print(result.collection_error or result.run_error or result.raw_tail)
    sys.exit(125)  # collection error / no tests: skip this commit


if __name__ == "__main__":
    main()
