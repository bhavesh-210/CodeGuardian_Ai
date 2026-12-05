"""Web app for CodeGuardian: a small FastAPI server + a single static page.

    python -m codeguardian.web          # opens http://127.0.0.1:8501

API (all JSON, local only):
    GET  /api/config                    model status, default settings, example projects
    POST /api/runs                      start a run -> {"id": ...}
    GET  /api/runs/{id}?since=N         new activity events + a summary of the run
    POST /api/runs/{id}/review          {"decision": "approve" | "reject" | "retry", "note": ""}
    GET  /api/runs/{id}/report          the Markdown report
    GET  /api/runs/{id}/patch           the committed fix as a .patch file
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import sys
import threading
import traceback
import uuid
from dataclasses import replace
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from langgraph.types import Command
from pydantic import BaseModel

from ..agent.graph import build_graph
from ..config import Settings, settings as default_settings
from ..llm import BaseLLM, LLMError, ScriptedLLM, get_llm
from .summary import summarize

ROOT = Path(__file__).resolve().parents[2]
STATIC = Path(__file__).with_name("static")
EXAMPLES = [
    {"id": "shop", "title": "Online shop", "path": "examples/shop", "demo": True,
     "desc": "Two bugs in two files: a discount off by one and a crash on unknown items.",
     "expect": "Fixes all 4 failing tests and shows the proof.", "preview": "ppfpffppf"},
    {"id": "issue", "title": "Bug report only", "path": "examples/issue_demo", "issue_file": "ISSUE.md",
     "desc": "No test fails yet. You describe the bug in words.",
     "expect": "Writes a failing test from the report first, then fixes it.", "preview": "ppn"},
    {"id": "conflict", "title": "Contradicting tests", "path": "examples/conflicting_tests",
     "desc": "Two tests that can never both pass.",
     "expect": "Refuses to fake a fix and explains why.", "preview": "pf"},
    {"id": "missing", "title": "Missing package", "path": "examples/unsolvable_missing_dep", "demo": True,
     "desc": "The code imports a package that doesn't exist.",
     "expect": "Stops straight away without calling the model.", "preview": "?"},
    # A real bug from a real open-source project (BugsInPy). Shown only after eval/run_real_bugs.command
    # has built the cases; old tqdm needs Python 3.10, so start the web app with .venv310 for it.
    {"id": "thefuck", "title": "Real bug: thefuck", "path": "eval/cases/bugsinpy/thefuck-1", "tests": "tests/rules",
     "install": False, "optional": True, "python": (3, 10),
     "desc": "thefuck, the open-source tool that corrects mistyped shell commands (15,000 lines, 1,431 tests), "
             "one commit before its developers fixed a real bug.",
     "expect": "Lists 2 failing tests. Pick the pip rule bug: the other fails only because Go isn't installed. "
               "Compare the fix with the developers' own (BugsInPy thefuck #1).",
     "preview": "pppppppppppff"},
    {"id": "tqdm", "title": "Real bug: tqdm", "path": "eval/cases/bugsinpy/tqdm-3", "tests": "tqdm/tests/tests_tqdm.py",
     "install": False, "optional": True, "python": (3, 10),
     "desc": "tqdm, the progress-bar library (6,000 lines, 27 files), one commit before its developers fixed a real bug.",
     "expect": "Finds the bug in tqdm/_tqdm.py and proves the fix. Compare with the developers' own fix (BugsInPy tqdm #3).",
     "preview": "ppppppppf"},
]


class RunSettings(BaseModel):
    max_attempts: int | None = None
    candidates: int | None = None
    flaky_reruns: int | None = None
    probes: bool | None = None
    bisect: bool | None = None
    repro_tests: bool | None = None
    mutation: bool | None = None
    test_paths: str | None = None   # e.g. "tests/unit" or "tqdm/tests/tests_tqdm.py" (space-separated)
    install_deps: bool = True


class StartRun(BaseModel):
    source: str
    issue: str = ""
    demo: bool = False
    test_only: bool = False
    settings: RunSettings = RunSettings()


class Review(BaseModel):
    decision: str
    note: str = ""
    bugs: list[int] = []


class Run:
    """One agent run, executed in a background thread so the page can poll it."""

    def __init__(self, source: str, issue: str, llm: BaseLLM, cfg: Settings, install_deps: bool, demo: bool,
                 *, test_only: bool = False):
        self.id = uuid.uuid4().hex[:10]
        self.source, self.issue, self.llm, self.demo = source, issue, llm, demo
        self.test_only = test_only
        self.graph = build_graph(llm, cfg, install_deps=install_deps, test_only=test_only)
        self.config = {"configurable": {"thread_id": self.id}, "recursion_limit": 100}
        self.events: list[dict] = []
        self.snapshot: dict = {}
        self.waiting = False
        self.waiting_for = ""        # "bugs" (choose what to fix) or "review" (approve the fix)
        self.busy = True
        self.error = ""
        self.lock = threading.Lock()

    def _drive(self, payload) -> None:
        interrupted, kind = False, ""
        try:
            for mode, chunk in self.graph.stream(payload, self.config, stream_mode=["values", "updates"]):
                with self.lock:
                    if mode == "values":
                        self.snapshot = chunk
                        continue
                    for node, update in chunk.items():
                        if node == "__interrupt__":
                            interrupted = True
                            value = update[0].value if update else {}
                            kind = value.get("kind", "review") if isinstance(value, dict) else "review"
                            continue
                        for ev in (update or {}).get("log", []):
                            self.events.append({"node": node, **ev})
        except Exception as e:  # noqa: BLE001 - surfaced in the UI
            with self.lock:
                self.error = f"{type(e).__name__}: {e}"
                self.trace = traceback.format_exc()
        finally:
            with self.lock:
                self.busy = False
                self.waiting = interrupted and not self.error
                self.waiting_for = kind if self.waiting else ""

    def start(self) -> None:
        payload = {"source": self.source}
        if self.issue:
            payload["issue"] = self.issue
        threading.Thread(target=self._drive, args=(payload,), daemon=True).start()

    def resume(self, decision: dict) -> None:
        threading.Thread(target=self._drive, args=(Command(resume=decision),), daemon=True).start()

    def state(self) -> dict:
        with self.lock:
            return self.snapshot


RUNS: dict[str, Run] = {}
app = FastAPI(title="CodeGuardian", docs_url=None, redoc_url=None)

# ---------------------------------------------------------------- hosted mode (e.g. a Hugging Face Space)
# CG_HOSTED=1        visitors may only run the bundled samples or public GitHub repos, never a server folder,
#                    and at most CG_MAX_RUNS runs work at the same time
# CG_ACCESS_CODE=..  every page and API call needs this code first (stored as a cookie after /login)
GITHUB_URL = re.compile(r"^https://github\.com/[\w.-]+/[\w.-]+?(\.git)?/?$")


def _hosted() -> bool:
    return os.environ.get("CG_HOSTED", "").strip().lower() in ("1", "true", "yes", "on")


def _access_token() -> str:
    code = os.environ.get("CG_ACCESS_CODE", "")
    return hashlib.sha256(("codeguardian:" + code).encode()).hexdigest() if code else ""


@app.middleware("http")
async def require_access_code(request: Request, call_next):
    token = _access_token()
    if not token or request.url.path in ("/login", "/favicon.ico") or request.url.path.startswith("/static/fonts/"):
        return await call_next(request)
    if hmac.compare_digest(request.cookies.get("cg_access", ""), token):
        return await call_next(request)
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": "Enter the access code first: reload the page."}, status_code=401)
    return RedirectResponse("/login", status_code=303)


LOGIN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CodeGuardian</title><style>
body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#0B0C0F;color:#EDEFF2;font:16px/1.5 -apple-system,system-ui,sans-serif}}
form{{width:min(360px,90vw);padding:28px;border:1px solid #2B3038;border-radius:18px;background:#111318}}
h1{{margin:0 0 6px;font-size:22px}} p{{margin:0 0 18px;color:#AAB0BB;font-size:14px}}
input{{box-sizing:border-box;width:100%;padding:12px 14px;border-radius:10px;border:1px solid #2B3038;background:#0B0C0F;color:inherit;font-size:16px}}
button{{margin-top:12px;width:100%;padding:12px;border:0;border-radius:10px;background:#FFD21F;color:#16181D;font-weight:700;font-size:16px;cursor:pointer}}
.err{{color:#F08A8A;margin:10px 0 0}}</style></head><body>
<form method="post" action="/login"><h1>CodeGuardian</h1><p>Enter the access code you were given.</p>
<label for="code" style="position:absolute;left:-9999px">Access code</label>
<input id="code" name="code" type="password" autocomplete="current-password" autofocus required>
<button type="submit">Open the app</button>{error}</form></body></html>"""


@app.get("/login", response_class=HTMLResponse)
def login_page() -> str:
    return LOGIN_PAGE.format(error="")


@app.post("/login")
def login(request: Request, code: str = Form("")):
    token = _access_token()
    if token and hmac.compare_digest(hashlib.sha256(("codeguardian:" + code).encode()).hexdigest(), token):
        response = RedirectResponse("/", status_code=303)
        response.set_cookie("cg_access", token, httponly=True, samesite="lax",
                            secure=request.url.scheme == "https", max_age=7 * 86400)
        return response
    return HTMLResponse(LOGIN_PAGE.format(error='<p class="err">That code is not right.</p>'), status_code=401)


def _providers(cfg: Settings) -> list[dict]:
    return [
        {"name": "Gemini", "model": cfg.gemini_model.split(",")[0], "fallbacks": cfg.gemini_model.split(",")[1:],
         "ready": bool(cfg.gemini_api_key)},
        {"name": "Groq", "model": cfg.groq_model.split(",")[0], "fallbacks": cfg.groq_model.split(",")[1:],
         "ready": bool(cfg.groq_api_key)},
        {"name": "Ollama", "model": cfg.ollama_model or "not set", "ready": bool(cfg.ollama_model), "local": True},
    ]


@app.get("/api/config")
def config() -> dict:
    cfg = default_settings
    examples = []
    for ex in EXAMPLES:
        if ex.get("optional") and not (ROOT / ex["path"]).is_dir():
            continue
        item = {k: v for k, v in ex.items() if k not in ("optional", "python")}
        item["path"] = str(ROOT / ex["path"])
        if ex.get("python") and sys.version_info[:2] > ex["python"]:
            item["needs"] = (f"Needs Python {ex['python'][0]}.{ex['python'][1]}: this app runs on "
                             f"{sys.version_info.major}.{sys.version_info.minor}. Start it with start_dashboard_py310.command.")
        if ex.get("issue_file"):
            f = ROOT / ex["path"] / ex["issue_file"]
            item["issue"] = f.read_text().strip() if f.exists() else ""
        examples.append(item)
    return {"providers": _providers(cfg), "has_model": any(p["ready"] for p in _providers(cfg)), "hosted": _hosted(),
            "defaults": {"max_attempts": cfg.max_attempts, "candidates": cfg.candidates,
                         "flaky_reruns": cfg.flaky_reruns, "probes": cfg.probes, "bisect": cfg.bisect,
                         "repro_tests": cfg.repro_tests, "mutation": cfg.mutation},
            "examples": examples}


@app.post("/api/runs")
def start_run(req: StartRun) -> dict:
    src = req.source.strip()
    if not src:
        raise HTTPException(400, "Enter a project folder or a GitHub URL.")
    is_url = src.startswith(("http://", "https://", "git@"))
    if _hosted():
        samples = {str(ROOT / ex["path"]) for ex in EXAMPLES}
        if not (GITHUB_URL.match(src) or str(Path(src)) in samples):
            raise HTTPException(400, "On this hosted version you can run the samples or a public GitHub repo "
                                     "(https://github.com/owner/repo). To fix a folder on your computer, run CodeGuardian locally.")
        limit = int(os.environ.get("CG_MAX_RUNS", "2"))
        if sum(1 for r in RUNS.values() if r.busy) >= limit:
            raise HTTPException(429, "The server is busy with other runs. Try again in a minute.")
        for old in [k for k, r in RUNS.items() if not r.busy][:-20]:   # keep memory bounded
            RUNS.pop(old, None)
    if not is_url:
        path = Path(src).expanduser()
        if not path.is_dir():
            raise HTTPException(400, f"Folder not found: {src}")
        src = str(path)
    s = req.settings
    overrides = {k: v for k, v in s.model_dump().items() if v is not None and k != "install_deps"}
    if "test_paths" in overrides:
        overrides["test_paths"] = " ".join(overrides["test_paths"].replace(",", " ").split())
    cfg = replace(default_settings, **overrides)
    if s.max_attempts:
        cfg = replace(cfg, hard_max_attempts=s.max_attempts + 1)
    demo = req.demo and not req.test_only
    try:
        if req.test_only:
            llm = ScriptedLLM({})
        elif demo:
            from ..demo import make_demo_llm
            llm = make_demo_llm()
        else:
            llm = get_llm(cfg)
    except LLMError:
        raise HTTPException(400, "No model is set up. Use Run tests only, run the offline shop example, or configure "
                                 "GEMINI_API_KEY, GROQ_API_KEY or OLLAMA_MODEL and restart.") from None
    run = Run(src, req.issue.strip(), llm, cfg, s.install_deps, demo, test_only=req.test_only)
    RUNS[run.id] = run
    run.start()
    return {"id": run.id}


def _get(run_id: str) -> Run:
    run = RUNS.get(run_id)
    if not run:
        raise HTTPException(404, "This run no longer exists. Start a new one.")
    return run


@app.get("/api/runs/{run_id}")
def poll(run_id: str, since: int = 0) -> dict:
    run = _get(run_id)
    with run.lock:
        events = run.events[since:]
        total = len(run.events)
        snapshot = run.snapshot
        busy, waiting, error, waiting_for = run.busy, run.waiting, run.error, run.waiting_for
    return {"events": events, "next": total,
            "summary": summarize(snapshot, busy=busy, waiting=waiting, error=error,
                                 usage=run.llm.usage.to_dict(), demo=run.demo, source=run.source, test_only=run.test_only,
                                 waiting_for=waiting_for)}


@app.post("/api/runs/{run_id}/review")
def review(run_id: str, body: Review) -> dict:
    run = _get(run_id)
    with run.lock:
        if not run.waiting or run.busy:
            raise HTTPException(409, "This run is not waiting for a review.")
        if run.waiting_for == "bugs":
            if body.decision not in ("fix", "stop"):
                raise HTTPException(400, "Decision must be fix or stop.")
            if body.decision == "fix" and not body.bugs:
                raise HTTPException(400, "Pick at least one bug to fix.")
            run.waiting, run.busy = False, True
            run.resume({"decision": body.decision, "bugs": body.bugs})
            return {"ok": True}
        if body.decision not in ("approve", "reject", "retry"):
            raise HTTPException(400, "Decision must be approve, reject or retry.")
        if body.decision == "retry" and not body.note.strip():
            raise HTTPException(400, "Write a note so the agent knows what to change.")
        run.waiting, run.busy = False, True
    run.resume({"decision": body.decision, "note": body.note.strip()})
    return {"ok": True}


@app.get("/api/runs/{run_id}/report", response_class=PlainTextResponse)
def report(run_id: str) -> str:
    text = _get(run_id).state().get("report")
    if not text:
        raise HTTPException(404, "The report is not ready yet.")
    return text


@app.get("/api/runs/{run_id}/patch")
def patch(run_id: str):
    p = (_get(run_id).state().get("pr") or {}).get("patch")
    if not p or not Path(p).exists():
        raise HTTPException(404, "No patch yet: approve the fix first.")
    return FileResponse(p, filename=Path(p).name, media_type="text/x-diff")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers=NO_CACHE)


class _FreshStatic(StaticFiles):
    """Always revalidate, so the browser never runs an old app.js after an update."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers.update(NO_CACHE)
        return response


NO_CACHE = {"Cache-Control": "no-cache"}
app.mount("/static", _FreshStatic(directory=STATIC), name="static")
