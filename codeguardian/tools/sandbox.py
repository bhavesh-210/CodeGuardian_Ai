"""Feature 1 - Project intake and sandbox.

Makes a safe working copy of the project, puts it under git on a fresh branch,
keeps a pristine `baseline/` copy (used by impact analysis and reproduction
tests), and runs every command with a timeout. The user's original code is
never touched.

Two isolation levels:
  * default - a temporary copy + per-test and per-run timeouts, with a separate
    venv when the target declares Python dependencies
  * Docker  - set CG_DOCKER_IMAGE (see Dockerfile.sandbox): every project command
    runs in a container with no network, 1 CPU and 1 GB of memory.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import sysconfig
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
        p = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, errors="replace",
                           timeout=timeout, env=full_env)
        return CmdResult(p.returncode, p.stdout, p.stderr)
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        err = e.stderr.decode(errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
        return CmdResult(-1, out, err + f"\n[timed out after {timeout}s]", timed_out=True)
    except OSError as e:
        return CmdResult(127 if isinstance(e, FileNotFoundError) else 126, "", str(e))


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
    test_paths: str = ""   # space-separated pytest paths to run instead of the whole suite (optional)

    def git(self, *args: str, timeout: int = 60, cwd: Path | None = None) -> CmdResult:
        return run(["git", *args], cwd=cwd or self.repo, timeout=timeout)

    def exec(self, args: list[str], cwd: Path | None = None, timeout: int = 300, env: dict | None = None) -> CmdResult:
        """Run the project's Python (`args` excludes the interpreter) on the host or in Docker."""
        cwd = Path(cwd or self.repo)
        env = dict(env or {})
        # Resolve code from the checkout under test before any installed copy.
        paths = [str(cwd)]
        if (cwd / "src").is_dir():
            paths.append(str(cwd / "src"))
        if not self.docker_image:
            inherited = env.get("PYTHONPATH", os.environ.get("PYTHONPATH"))
            if inherited:
                paths.append(inherited)
            env["PYTHONPATH"] = os.pathsep.join(paths)
            python_dir = Path(self.python).parent
            if python_dir.parent == self.root / ".venv":
                env["VIRTUAL_ENV"] = str(python_dir.parent)
                env["PATH"] = os.pathsep.join((str(python_dir), env.get("PATH", os.environ.get("PATH", os.defpath))))
            return run([self.python, *args], cwd=cwd, timeout=timeout, env=env)
        deps = self.root / ".deps"
        docker = ["docker", "run", "--rm", "--network", "none", "--memory", "1g", "--cpus", "1",
                  "-v", f"{self.root}:{self.root}", "-v", f"{PACKAGE_DIR}:{PACKAGE_DIR}:ro",
                  "-w", str(cwd), "-e", "PYTHONDONTWRITEBYTECODE=1"]
        if deps.exists():
            paths.append(str(deps))
        if env.get("PYTHONPATH"):
            paths.append(env["PYTHONPATH"])
        env["PYTHONPATH"] = ":".join(paths)
        for k, v in env.items():
            docker += ["-e", f"{k}={v}"]
        # +30s so docker's own start-up never eats the project's time budget
        return run([*docker, self.docker_image, self.python, *args], cwd=cwd, timeout=timeout + 30)

    def to_dict(self) -> dict:
        return {k: str(v) for k, v in self.__dict__.items()}

    @staticmethod
    def from_dict(d: dict) -> "Sandbox":
        return Sandbox(d["run_id"], Path(d["root"]), Path(d["repo"]), Path(d["baseline"]), d["branch"],
                       d["python"], d["source"], d.get("docker_image", ""), d.get("test_paths", ""))


def _git_identity(repo: Path) -> None:
    """Local git settings for the sandbox copy only (the user's own config is never touched).

    Commits here run unattended, so anything that needs the user (commit signing with a GPG
    passphrase, the project's own git hooks) would make them fail silently and leave the repo
    without a HEAD. The sandbox is a throwaway copy: sign nothing, run no hooks."""
    for key, value in (("user.email", "codeguardian@local"), ("user.name", "CodeGuardian AI"),
                       ("commit.gpgsign", "false"), ("tag.gpgsign", "false"),
                       ("core.hooksPath", str(repo / ".git" / "codeguardian-no-hooks"))):
        run(["git", "config", key, value], repo)


class SandboxSetupError(RuntimeError):
    def __init__(self, sandbox: Sandbox, message: str):
        self.sandbox = sandbox
        super().__init__(message)


def create_sandbox(source: str, workspace_root: str = ".codeguardian_runs", install_deps: bool = True,
                   docker_image: str = "", test_paths: str = "") -> Sandbox:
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
    why = ""
    if run(["git", "rev-parse", "--verify", "-q", "HEAD"], repo).returncode != 0:
        # fail here with the reason, not later as "git worktree add failed: invalid reference: HEAD"
        why = run(["git", "commit", "--allow-empty", "-q", "-m", f"{SNAPSHOT_PREFIX} snapshot"], repo).output.strip()
    if run(["git", "rev-parse", "--verify", "-q", "HEAD"], repo).returncode != 0:
        raise RuntimeError("Could not create the first git commit in the working copy, so fixes can't be "
                           f"tested safely. git said: {why[-400:] or 'no output'}")

    branch = f"codeguardian/fix-{run_id}"
    run(["git", "checkout", "-q", "-b", branch], repo)
    shutil.copytree(repo, baseline, ignore=IGNORE)

    python = "python" if docker_image else sys.executable
    sb = Sandbox(run_id, root, repo, baseline, branch, python, source, docker_image, test_paths.strip())
    if install_deps:
        _install_environment(sb)
    return sb


def _install_environment(sb: Sandbox) -> None:
    req = sb.repo / "requirements.txt"
    pyproject = sb.repo / "pyproject.toml"
    is_package = (sb.repo / "setup.py").is_file() or (pyproject.is_file() and bool(re.search(
        r"^\s*\[(?:build-system|project|tool\.poetry)\]\s*(?:#.*)?$", pyproject.read_text(), re.MULTILINE)))
    if not req.is_file() and not is_package:
        return

    # Package builds can write metadata into their source directory. Keep this
    # checkout for local editable dependencies and out of the repair diff.
    stage = add_worktree(sb, "dependency-setup")
    if sb.docker_image:
        deps = sb.root / ".deps"
        deps.mkdir()
        pip = ["docker", "run", "--rm", "-v", f"{sb.root}:{sb.root}", "-w", str(stage),
               sb.docker_image, sb.python, "-m", "pip", "install", "--target", str(deps), "--upgrade"]
    else:
        venv = sb.root / ".venv"
        _setup_command(sb, [sys.executable, "-m", "venv", str(venv)], sb.root, 120,
                       "Could not create the project virtual environment.")
        sb.python = str(venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))
        pip = [sb.python, "-m", "pip", "install"]

    if req.is_file():
        _setup_command(sb, [*pip, "-r", req.name], stage, 600, "Could not install requirements.txt.")
    if is_package:
        _setup_command(sb, [*pip, "."], stage, 600, "Could not install the project package.")
    if not sb.docker_image:
        _add_agent_tools(sb)


def _setup_command(sb: Sandbox, cmd: list[str], cwd: Path, timeout: int, message: str) -> CmdResult:
    result = run(cmd, cwd=cwd, timeout=timeout)
    if result.returncode != 0:
        raise SandboxSetupError(sb, f"{message}\n{result.output.strip()[-2400:]}")
    return result


def _add_agent_tools(sb: Sandbox) -> None:
    # A venv created from an existing venv does not inherit that venv's
    # packages via --system-site-packages. Add the actual agent site dirs
    # after the target has installed its own dependencies.
    result = _setup_command(sb, [sb.python, "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
                            sb.root, 30, "Could not locate the project virtual environment's packages.")
    site = Path(result.stdout.strip())
    paths = set(sysconfig.get_path(key) for key in ("purelib", "platlib"))
    try:
        (site / "codeguardian-agent-tools.pth").write_text("\n".join(sorted(paths)) + "\n")
    except OSError as e:
        raise SandboxSetupError(sb, f"Could not expose CodeGuardian's test tools.\n{e}") from e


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
