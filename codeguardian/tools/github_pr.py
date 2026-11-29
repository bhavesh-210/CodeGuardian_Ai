"""Feature 7 (PR part) - commit the approved fix and open a Pull Request.

For a GitHub source with a GITHUB_TOKEN: push the branch and open a PR whose
description is the CodeGuardian report. For a local folder: commit on the
branch and export a .patch file next to the report.
"""
from __future__ import annotations

import re
from pathlib import Path

from .sandbox import Sandbox


def _parse_github(url: str) -> tuple[str, str] | None:
    m = re.search(r"github\.com[:/]([^/]+)/([^/.]+?)(?:\.git)?/?$", url)
    return (m.group(1), m.group(2)) if m else None


def commit_fix(sb: Sandbox, title: str) -> str:
    sb.git("add", "-A")
    sb.git("reset", "-q", "--", ".codeguardian")
    sb.git("commit", "-q", "-m", title)
    return sb.git("rev-parse", "HEAD").stdout.strip()


def export_patch(sb: Sandbox, out_dir: Path, start: str = "") -> Path:
    """All commits made by the agent (kept partial fixes + the final fix) as one patch file."""
    out_dir.mkdir(parents=True, exist_ok=True)
    patch = out_dir / f"codeguardian-{sb.run_id}.patch"
    rng = f"{start}..HEAD" if start else "-1"
    patch.write_text(sb.git("format-patch", "--stdout", rng).stdout)
    return patch


def open_pull_request(sb: Sandbox, title: str, body: str, token: str) -> dict:
    """Push the branch and open a PR. Returns {'url': ...} or {'error': ...}."""
    gh = _parse_github(sb.source)
    if not gh:
        return {"error": "Source is not a GitHub URL; patch exported instead."}
    if not token:
        return {"error": "GITHUB_TOKEN is not set; patch exported instead."}
    owner, name = gh
    push_url = f"https://x-access-token:{token}@github.com/{owner}/{name}.git"
    res = sb.git("push", push_url, f"{sb.branch}:{sb.branch}", timeout=120)
    if res.returncode != 0:
        return {"error": "git push failed: " + res.output.replace(token, "***")[-500:]}
    try:
        from github import Github

        repo = Github(token).get_repo(f"{owner}/{name}")
        pr = repo.create_pull(title=title, body=body, head=sb.branch, base=repo.default_branch)
        return {"url": pr.html_url}
    except Exception as e:  # noqa: BLE001
        return {"error": f"Could not open PR: {e}"}
