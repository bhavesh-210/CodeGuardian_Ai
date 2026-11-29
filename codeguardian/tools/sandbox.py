"""Feature 1 - Project intake and sandbox.

Makes a safe working copy of the project, puts it under git on a fresh branch,
keeps a pristine `baseline/` copy (used by impact analysis and reproduction
tests), and runs every command with a timeout. The user's original code is
never touched.

Two isolation levels:
  * default - a temporary copy + per-test and per-run timeouts (+ a venv if the
    project has requirements.txt)
  * Docker  - set CG_DOCKER_IMAGE (see Dockerfile.sandbox): every project command
    runs in a container with no network, 1 CPU and 1 GB of memory.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

IGNORE = shutil.ignore_patterns(
    ".git", "__pycache__", "*.pyc", ".pytest_cache", ".venv", "venv", "node_modules",
    ".codeguardian_runs", ".mypy_cache", ".ruff_cache", "*.egg-info", ".hypothesis",
)
PACKAGE_DIR = Path(__file__).resolve().parents[1]   # codeguardian/ (holds helper scripts)
SNAPSHOT_PREFIX = "CodeGuardian:"


@dataclass
class CmdResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False

    @property
    def output(self) -> str:
        return (self.stdout or "") + (self.stderr or "")


def run(cmd: list[str], cwd: str | Path, timeout: int = 300, env: dict | None = None) -> CmdResult:
    """Run a command on the host with a hard timeout. Never raises on failure."""
    full_env = os.environ.copy()
    full_env["PYTHONDONTWRITEBYTECODE"] = "1"
    full_env.pop("PYTEST_ADDOPTS", None)
    if env:
        full_env.update(env)
    try:
        p = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, timeout=timeout, env=full_env)
        return CmdResult(p.returncode, p.stdout, p.stderr)
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
        err = e.stderr.decode() if isinstance(e.stderr, bytes) else (e.stderr or "")
        return CmdResult(-1, out, err + f"\n[timed out after {timeout}s]", timed_out=True)


@dataclass
class Sandbox:
    run_id: str
    root: Path          # .codeguardian_runs/<run_id>
    repo: Path          # working copy the agent edits
    baseline: Path      # pristine copy, never edited
    branch: str
    python: str         # interpreter used to run the project's code
    source: str         # original path or URL
    docker_image: str = ""

    def git(self, *args: str, timeout: int = 60, cwd: Path | None = None) -> CmdResult:
        return run(["git", *args], cwd=cwd or self.repo, timeout=timeout)

    def exec(self, args: list[str], cwd: Path | None = None, timeout: int = 300, env: dict | None = None) -> CmdResult:
        """Run the project's Python (`args` excludes the interpreter) on the host or in Docker."""
        cwd = Path(cwd or self.repo)
        if not self.docker_image:
            return run([self.python, *args], cwd=cwd, timeout=timeout, env=env)
        deps = self.root / ".deps"
        docker = ["docker", "run", "--rm", "--network", "none", "--memory", "1g", "--cpus", "1",
                  "-v", f"{self.root}:{self.root}", "-v", f"{PACKAGE_DIR}:{PACKAGE_DIR}:ro",
                  "-w", str(cwd), "-e", "PYTHONDONTWRITEBYTECODE=1"]
        if deps.exists():
            docker += ["-e", f"PYTHONPATH={deps}"]
        for k, v in (env or {}).items():
            docker += ["-e", f"{k}={v}"]
        # +30s so docker's own start-up never eats the project's time budget
        return run([*docker, self.docker_image, self.python, *args], cwd=cwd, timeout=timeout + 30)

    def to_dict(self) -> dict:
        return {k: str(v) for k, v in self.__dict__.items()}

    @staticmethod
    def from_dict(d: dict) -> "Sandbox":
        return Sandbox(d["run_id"], Path(d["root"]), Path(d["repo"]), Path(d["baseline"]), d["branch"],
                       d["python"], d["source"], d.get("docker_image", ""))


def _git_identity(repo: Path) -> None:
    run(["git", "config", "user.email", "codeguardian@local"], repo)
    run(["git", "config", "user.name", "CodeGuardian AI"], repo)


def create_sandbox(source: str, workspace_root: str = ".codeguardian_runs", install_deps: bool = True,
                   docker_image: str = "") -> Sandbox:
    """Copy a local folder (or clone a GitHub URL) into an isolated working directory."""
    run_id = uuid.uuid4().hex[:8]
    root = Path(workspace_root).resolve() / run_id
    root.mkdir(parents=True, exist_ok=True)
    repo = root / "repo"
    baseline = root / "baseline"

    if source.startswith(("http://", "https://", "git@")):
        res = run(["git", "clone", "--depth", "50", source, str(repo)], cwd=root, timeout=300)
        if res.returncode != 0:
            raise RuntimeError(f"git clone failed: {res.output[-2000:]}")
    else:
        src = Path(source).resolve()
        if not src.is_dir():
            raise FileNotFoundError(f"Project folder not found: {src}")
        shutil.copytree(src, repo, ignore=IGNORE)
        # keep git history if the source has it (needed for PRs and for the bug-origin finder)
        if (src / ".git").is_dir():
            shutil.copytree(src / ".git", repo / ".git")

    if not (repo / ".git").is_dir():
        run(["git", "init", "-q"], repo)
        _git_identity(repo)
        run(["git", "add", "-A"], repo)
        run(["git", "commit", "-q", "-m", f"{SNAPSHOT_PREFIX} initial snapshot"], repo)
    _git_identity(repo)
    exclude = repo / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with exclude.open("a") as fh:
        fh.write("\n.codeguardian/\n__pycache__/\n*.pyc\n.coverage\n.hypothesis/\n")
    # commit any uncommitted local changes so diffs only show the agent's work
    run(["git", "add", "-A"], repo)
    run(["git", "commit", "-q", "-m", f"{SNAPSHOT_PREFIX} snapshot of working tree"], repo)

    branch = f"codeguardian/fix-{run_id}"
    run(["git", "checkout", "-q", "-b", branch], repo)
    shutil.copytree(repo, baseline, ignore=IGNORE)

    python = "python" if docker_image else sys.executable
    sb = Sandbox(run_id, root, repo, baseline, branch, python, source, docker_image)
    req = repo / "requirements.txt"
    if install_deps and req.exists():
        if docker_image:
            _docker_install(sb, req)
        else:
            sb.python = _make_venv(root, repo, req)
    return sb


def _make_venv(root: Path, repo: Path, req: Path) -> str:
    """Per-run venv that still sees the agent's own tools (pytest, coverage, hypothesis)."""
    venv = root / ".venv"
    res = run([sys.executable, "-m", "venv", "--system-site-packages", str(venv)], cwd=root, timeout=120)
    if res.returncode != 0:
        return sys.executable
    py = str(venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))
    run([py, "-m", "pip", "install", "-q", "-r", str(req)], cwd=repo, timeout=600)
    return py


def _docker_install(sb: Sandbox, req: Path) -> None:
    """Install requirements into <root>/.deps (the only step allowed to use the network)."""
    deps = sb.root / ".deps"
    deps.mkdir(exist_ok=True)
    run(["docker", "run", "--rm", "-v", f"{sb.root}:{sb.root}", "-w", str(sb.repo), sb.docker_image,
         sb.python, "-m", "pip", "install", "-q", "--target", str(deps), "-r", str(req)], cwd=sb.root, timeout=900)


def reset_to_clean(sb: Sandbox) -> None:
    """Throw away uncommitted edits (used after a failed attempt)."""
    sb.git("reset", "-q", "--hard")
    sb.git("clean", "-q", "-fd", "-e", ".codeguardian")


def current_diff(sb: Sandbox, cwd: Path | None = None) -> str:
    sb.git("add", "-A", "-N", cwd=cwd)  # include new files in the diff
    return sb.git("diff", cwd=cwd).stdout


def changed_files(sb: Sandbox, cwd: Path | None = None) -> list[str]:
    sb.git("add", "-A", "-N", cwd=cwd)
    out = sb.git("diff", "--name-only", cwd=cwd).stdout
    return [line.strip() for line in out.splitlines() if line.strip()]


def diff_since(sb: Sandbox, start: str) -> str:
    """Everything changed since `start` (kept partial fixes + current edits)."""
    sb.git("add", "-A", "-N")
    return sb.git("diff", start).stdout


def files_since(sb: Sandbox, start: str) -> list[str]:
    sb.git("add", "-A", "-N")
    return [x.strip() for x in sb.git("diff", "--name-only", start).stdout.splitlines() if x.strip()]


def add_worktree(sb: Sandbox, name: str, ref: str = "HEAD") -> Path:
    """A separate checkout of the repo (used to test candidate fixes in parallel)."""
    path = sb.root / "worktrees" / name
    if path.exists():
        remove_worktree(sb, path)
    path.parent.mkdir(exist_ok=True)
    res = sb.git("worktree", "add", "-q", "--detach", str(path), ref)
    if res.returncode != 0:
        raise RuntimeError("git worktree add failed: " + res.output[-500:])
    return path


def remove_worktree(sb: Sandbox, path: Path) -> None:
    sb.git("worktree", "remove", "--force", str(path))
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)
    sb.git("worktree", "prune")


def user_commits(sb: Sandbox) -> list[tuple[str, str]]:
    """(sha, subject) of the project's own commits, newest first (CodeGuardian snapshots excluded)."""
    out = sb.git("log", "--format=%H%x09%s").stdout
    commits = []
    for line in out.splitlines():
        sha, _, subject = line.partition("\t")
        if not subject.startswith(SNAPSHOT_PREFIX):
            commits.append((sha, subject))
    return commits
