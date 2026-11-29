"""Feature 4 (apply part) + Feature 10 (no-repeat guard).

The LLM writes edits as SEARCH/REPLACE blocks, which are far more reliable
than asking a model to produce a valid unified diff:

    FILE: src/cart.py
    <<<<<<< SEARCH
        if qty > 0:
    =======
        if qty >= 0:
    >>>>>>> REPLACE

Edits are applied to the working copy, then `git diff` gives the real diff,
which is hashed so the same patch can never be tried twice.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

# Tolerant on purpose: small local models write "File:", "**FILE:**", "FILE `x.py`", put a ```python fence
# between the file line and the block, or vary the number of < = > characters.
BLOCK_RE = re.compile(
    r"\*{0,2}FILE\*{0,2}:?\*{0,2}[ \t]*`?(?P<file>[^\n`*]+?)`?\*{0,2}[ \t]*\n"
    r"(?:```[\w+-]*[ \t]*\n)?[ \t]*<{5,9}[ \t]*SEARCH[ \t]*\n(?P<search>.*?)\n?[ \t]*={5,9}[ \t]*\n"
    r"(?P<replace>.*?)\n?[ \t]*>{5,9}[ \t]*REPLACE",
    re.DOTALL | re.IGNORECASE,
)
# "  12 | code" - the line-number prefix we show in prompts, which models sometimes copy back
LINE_PREFIX = re.compile(r"^[ \t]*\d+[ \t]?\|[ \t]?")


@dataclass
class Edit:
    file: str
    search: str
    replace: str


class PatchError(Exception):
    pass


def _strip_line_numbers(text: str) -> str:
    lines = text.splitlines()
    numbered = [line for line in lines if line.strip()]
    if numbered and all(LINE_PREFIX.match(line) for line in numbered):
        return "\n".join(LINE_PREFIX.sub("", line, count=1) if line.strip() else line for line in lines)
    return text


def parse_edits(text: str) -> list[Edit]:
    edits = []
    for m in BLOCK_RE.finditer(text):
        file = m.group("file").strip().strip("`").strip()
        if file.startswith("./"):
            file = file[2:]
        edits.append(Edit(file, _strip_line_numbers(m.group("search")), _strip_line_numbers(m.group("replace"))))
    return edits


def _find_loose(content: str, search: str) -> tuple[int, int] | None:
    """Match ignoring trailing whitespace and common indentation drift."""
    c_lines = content.splitlines(keepends=True)
    s_lines = [line.rstrip() for line in search.splitlines()]
    while s_lines and not s_lines[0].strip():
        s_lines.pop(0)
    while s_lines and not s_lines[-1].strip():
        s_lines.pop()
    if not s_lines:
        return None
    n = len(s_lines)
    hits = []
    for i in range(len(c_lines) - n + 1):
        window = [line.rstrip("\n").rstrip() for line in c_lines[i:i + n]]
        if [w.strip() for w in window] == [s.strip() for s in s_lines]:
            hits.append(i)
    if len(hits) != 1:
        return None
    i = hits[0]
    start = sum(len(line) for line in c_lines[:i])
    end = start + sum(len(line) for line in c_lines[i:i + n])
    return start, end


def _reindent(replace: str, search: str, original: str) -> str:
    """If the match was loose, shift the replacement to the original indentation."""
    def indent(s: str) -> int:
        for line in s.splitlines():
            if line.strip():
                return len(line) - len(line.lstrip())
        return 0
    delta = indent(original) - indent(search)
    if delta == 0:
        return replace
    out = []
    for line in replace.splitlines():
        if not line.strip():
            out.append(line)
        elif delta > 0:
            out.append(" " * delta + line)
        else:
            out.append(line[min(-delta, len(line) - len(line.lstrip())):])
    return "\n".join(out)


def apply_edits(repo: Path, edits: list[Edit]) -> list[str]:
    """Apply edits in place. Raises PatchError with a clear reason on failure."""
    if not edits:
        raise PatchError("The response contained no valid SEARCH/REPLACE blocks.")
    touched = []
    for e in edits:
        rel = e.file.lstrip("./") if e.file.startswith("./") else e.file
        path = (repo / rel).resolve()
        if repo.resolve() not in path.parents and path != repo.resolve():
            raise PatchError(f"Edit points outside the project: {e.file}")
        if not e.search.strip():
            # creating a new file
            if path.exists():
                raise PatchError(f"Empty SEARCH block for existing file {rel}")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(e.replace.rstrip("\n") + "\n")
            touched.append(rel)
            continue
        if not path.exists():
            raise PatchError(f"File not found: {rel}")
        content = path.read_text()
        count = content.count(e.search)
        if count == 1:
            content = content.replace(e.search, e.replace, 1)
        elif count > 1:
            raise PatchError(f"SEARCH text appears {count} times in {rel}; include more surrounding lines.")
        else:
            span = _find_loose(content, e.search)
            if span is None:
                raise PatchError(f"SEARCH text not found in {rel}. Copy the lines exactly as they are in the file.")
            start, end = span
            original = content[start:end]
            new = _reindent(e.replace, e.search, original)
            if original.endswith("\n") and not new.endswith("\n"):
                new += "\n"
            content = content[:start] + new + content[end:]
        path.write_text(content)
        touched.append(rel)
    return touched


def diff_hash(diff: str) -> str:
    """Hash of the change itself, ignoring whitespace and git header noise."""
    keep = []
    for line in diff.splitlines():
        if line.startswith(("+++", "---", "index ", "diff --git", "@@")):
            continue
        if line.startswith(("+", "-")):
            keep.append(line[0] + re.sub(r"\s+", "", line[1:]))
    return hashlib.sha256("\n".join(keep).encode()).hexdigest()[:16]


def diff_stats(diff: str) -> tuple[int, int]:
    added = sum(1 for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in diff.splitlines() if line.startswith("-") and not line.startswith("---"))
    return added, removed


def added_lines(diff: str) -> list[str]:
    return [line[1:] for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++")]
