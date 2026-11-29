"""Feature 2 - Test runner and error collector.

Runs pytest inside the sandbox and turns the JSON report into structured
failure records the agent can reason about.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .sandbox import Sandbox

REPORT_DIR = ".codeguardian"
CONFIG_FILES = ("pytest.ini", ".pytest.ini", "tox.ini", "setup.cfg")


def _has_own_config(workdir: Path) -> bool:
    if any((workdir / f).exists() for f in CONFIG_FILES):
        return True
    pp = workdir / "pyproject.toml"
    return pp.exists() and "[tool.pytest" in pp.read_text(errors="ignore")


def isolation_args(workdir: Path) -> list[str]:
    """Pin pytest to the project folder, so a pytest.ini or conftest.py in a PARENT folder
    can never change how tests are found or named."""
    args = [f"--rootdir={workdir}", f"--confcutdir={workdir}"]
    if not _has_own_config(workdir):
        (workdir / REPORT_DIR).mkdir(exist_ok=True)
        empty = workdir / REPORT_DIR / "pytest.ini"
        empty.write_text("[pytest]\n")
        args.append(f"-c={empty}")
    return args


@dataclass
class Frame:
    path: str
    lineno: int
    message: str = ""


@dataclass
class Failure:
    nodeid: str
    outcome: str                 # "failed" or "error"
    exc_type: str
    message: str
    frames: list[Frame] = field(default_factory=list)
    longrepr: str = ""

    @property
    def signature(self) -> str:
        """Short fingerprint used to notice 'same error again'."""
        return f"{self.nodeid}|{self.exc_type}|{self.message[:120]}"

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class TestResult:
    passed: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    failures: list[Failure] = field(default_factory=list)
    collection_error: str = ""
    timed_out: bool = False
    raw_tail: str = ""

    @property
    def total(self) -> int:
        return len(self.passed) + len(self.failed)

    @property
    def all_green(self) -> bool:
        return not self.failed and not self.collection_error and self.total > 0

    def to_dict(self) -> dict:
        d = asdict(self)
        return d

    @staticmethod
    def from_dict(d: dict) -> "TestResult":
        fails = [Failure(**{**f, "frames": [Frame(**fr) for fr in f.get("frames", [])]}) for f in d.get("failures", [])]
        return TestResult(d.get("passed", []), d.get("failed", []), fails,
                          d.get("collection_error", ""), d.get("timed_out", False), d.get("raw_tail", ""))


def _parse_exc(message: str, longrepr: str) -> tuple[str, str]:
    """Pull 'ExceptionType' and the message out of pytest's crash message."""
    msg = (message or "").strip()
    if ":" in msg.split("\n")[0]:
        head, _, rest = msg.partition(":")
        if head.replace(".", "").replace("_", "").isalnum() and " " not in head.strip():
            return head.strip(), rest.strip()
    for line in reversed(longrepr.splitlines()):
        line = line.strip()
        if line.startswith("E ") and ":" in line:
            head, _, rest = line[2:].partition(":")
            return head.strip(), rest.strip()
    return "AssertionError" if "assert" in msg.lower() else "Error", msg


def run_tests(sb: Sandbox, nodeids: list[str] | None = None, timeout_per_test: int = 10,
              suite_timeout: int = 300, extra_args: list[str] | None = None,
              cwd: Path | None = None) -> TestResult:
    """Run pytest (all tests, or only `nodeids`) and return structured results."""
    workdir = Path(cwd or sb.repo)
    out_dir = workdir / REPORT_DIR
    out_dir.mkdir(exist_ok=True)
    report = out_dir / "report.json"
    if report.exists():
        report.unlink()
    cmd = ["-m", "pytest", "-q", "-p", "no:cacheprovider", "--json-report", *isolation_args(workdir),
           f"--json-report-file={report}", f"--timeout={timeout_per_test}", "-o", "console_output_style=classic"]
    cmd += extra_args or []
    cmd += nodeids or []
    res = sb.exec(cmd, cwd=workdir, timeout=suite_timeout)

    result = TestResult(timed_out=res.timed_out, raw_tail=res.output[-3000:])
    if not report.exists():
        result.collection_error = res.output[-3000:] or "pytest produced no report"
        return result

    data = json.loads(report.read_text())
    for col in data.get("collectors", []):
        if col.get("outcome") == "failed":
            result.collection_error += f"{col.get('nodeid')}: {col.get('longrepr', '')[-1500:]}\n"

    for t in data.get("tests", []):
        nodeid, outcome = t["nodeid"], t["outcome"]
        if outcome in ("passed", "xpassed"):
            result.passed.append(nodeid)
        elif outcome in ("failed", "error"):
            result.failed.append(nodeid)
            phase = t.get("call") if t.get("call", {}).get("outcome") == "failed" else (t.get("setup") or t.get("call") or {})
            crash = phase.get("crash") or {}
            longrepr = phase.get("longrepr", "") or ""
            exc_type, message = _parse_exc(crash.get("message", ""), longrepr)
            frames = [Frame(fr.get("path", ""), int(fr.get("lineno", 0) or 0), fr.get("message", ""))
                      for fr in phase.get("traceback", []) or []]
            result.failures.append(Failure(nodeid, outcome, exc_type, message[:500], frames, longrepr[-2500:]))
        # skipped / xfailed tests are ignored on purpose
    return result
