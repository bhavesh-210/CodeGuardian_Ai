# CodeGuardian AI

An autonomous agent that takes a Python project with failing tests (or just a bug report), **finds the
bugs and tells you where they are** (file, line, cause, evidence), fixes the ones you pick, **proves** the
fix, and opens a Pull Request for a human to approve.

Team **Loop De Loop** (Prateek Gupta, Bhavesh Sharma), Agentic AI course, Newton School of Technology.

```
setup → run_tests ──(no failing test + bug report)──► write_issue_test ─┐
            │◄──────────────────────────────────────────────────────────┘
            ▼
        localize (Ochiai + git bisect) → hypothesize → investigate (sandbox probes)
            → diagnose (bug list: file, line, cause) → choose_bugs (you pick, or stop: no code changed)
            → generate_candidates ══Send══► evaluate_candidate × N (parallel git worktrees)
            → select_candidate → validate_patch (guardrails) → apply_and_test
                                      ▲                            │ fail          │ pass
                                      └──── hypothesize ◄── reflect ◄┘             ▼
                                         (budget used → report)      impact → repro_test → test_strength
                                                                       → report → human_review → open_pr
```

## Why not just use Claude Code / Codex / ChatGPT?

| | General coding agents | CodeGuardian |
| --- | --- | --- |
| Test tampering, regressions, huge patches | Asked not to in a prompt | **Rejected by code** before a fix counts |
| Finding the bug | Read the traceback | **Ochiai fault localization**, **git bisect** bug origin, hypotheses **checked by probes** |
| Candidate fixes | One at a time | **Best-of-N** in parallel git worktrees, best one picked by test results |
| Retries | Free-form | Reflection notes, **no-repeat patch hash**, adaptive budget |
| After tests pass | Done | **Impact analysis** (old vs new function on hundreds of inputs), **mutation check** of test strength, **regression test** proven to fail-before / pass-after |
| Flaky tests | Often "fixed" | **Detected and reported**, never patched |
| Before changing code | Starts editing | **Scan first**: lists each bug with file, line and evidence, you choose what to fix |
| Cost | Paid models | Free tiers: Gemini 3.8 Flash, with Groq (gpt-oss-120b) and local Ollama as fallbacks |

## Quick start

```bash
git clone https://github.com/bhavesh-210/CodeGuardian_Ai && cd CodeGuardian_Ai
python -m venv .venv && source .venv/bin/activate        # Windows: .venv\Scripts\activate
python -m pip install -e '.[test]'
cp .env.example .env        # add GEMINI_API_KEY (free: https://aistudio.google.com/apikey)

python -m pytest                          # no API key needed (needs git installed)
codeguardian examples/shop --demo        # offline demo, no API key needed
codeguardian examples/shop               # real run with Gemini
python -m codeguardian.web               # web app at http://127.0.0.1:8501
```

More ways to run it:

```bash
codeguardian examples/issue_demo --issue-file examples/issue_demo/ISSUE.md   # bug report → failing test → fix
codeguardian https://github.com/you/repo                                      # clone, fix, open a PR (needs GITHUB_TOKEN)
codeguardian path/to/project --fast                                           # fewer LLM calls (free-tier friendly)
codeguardian path/to/project --candidates 3 --docker codeguardian-sandbox     # best-of-3, run code in Docker
codeguardian path/to/project --test-only                                     # run the project's tests without a model
codeguardian path/to/project --scan                                          # list the bugs, change nothing
codeguardian path/to/project --tests "tests/unit"                            # big repo: only run these test paths
```

**Scan first, fix on approval.** Every run stops after diagnosis with a bug list: for each bug the file
and line, the faulty code, the cause, the failing tests it explains, and the evidence (traceback, Ochiai
rank, probe result, commit that introduced it). You pick the bugs to fix (`a`, `1,3`, or `n` to stop);
the web app shows the same list with checkboxes. Nothing is changed until you choose. `--scan` stops
there; `--auto-approve` (and the CI bot) fix all of them.

**Large repositories.** When a suite has more than 150 tests (`CG_FOCUS_THRESHOLD`), candidate fixes and
mutants are screened with the related tests only (the failing tests' files and test files that import a
changed module), and the full suite runs once on the chosen fix. `--tests` / `CG_TEST_PATHS` limits the
run to part of the suite (in the web app: **Big or older project? Choose which tests to run**).

**Real bugs in the web app.** After `eval/run_real_bugs.command` has built the BugsInPy cases, the web app
shows two more samples: *Real bug: thefuck* (1,431 tests; pick the pip rule bug, the other failing test only
needs Go installed) and *Real bug: tqdm*. These 2019 projects need Python 3.10, so start the app with
`start_dashboard_py310.command`. Compare the agent's fix with the developers' own in
`.bugsinpy/projects/<project>/bugs/<n>/bug_patch.txt`.

**Speed and free-tier limits.** Every cloud request has a timeout (`CG_LLM_TIMEOUT`, 60 s), and a model that
is rate-limited, times out or is down is skipped for a while instead of being waited for on every call.
`GEMINI_MODEL` can list fallbacks (`gemini-3.8-flash,gemini-3.5-flash,gemini-3.5-flash-lite`). When no model
answers at all, the run stops at once with that reason instead of using up its attempts.

The CLI pauses before committing: `y` approves, `n` rejects, `r` sends the agent back with your note.
Use **Run tests only** in the dashboard to inspect test results and download the report without a model.
CodeGuardian installs `requirements.txt` and standard Python packages declared by `pyproject.toml` or `setup.py`.
Use `--no-install` if the project's dependencies are already available in the current Python environment.

## Hosting (Render, free)

The `Dockerfile` runs the web app as a hosted service. With `CG_HOSTED=1` (set in the image) visitors can only
run the samples or public GitHub repos, at most `CG_MAX_RUNS` runs work at once, and every page needs the
access code in `CG_ACCESS_CODE`, because the app runs code from the repos it is given.

On [Render](https://render.com): **New → Blueprint**, pick this repository (`render.yaml` sets up a free Docker
web service), and enter `GEMINI_API_KEY` and `CG_ACCESS_CODE` when asked. A full run of the shop sample peaks at
about 220 MB, inside the free plan's 512 MB. The free service sleeps after 15 idle minutes; the next visit
wakes it in about a minute.

`deploy/huggingface/` publishes the same image as a Hugging Face Docker Space (needs a PRO account).

## Features and where they live

| Feature | What it does | File |
| --- | --- | --- |
| Sandbox | Working copy on a `codeguardian/fix-*` branch, pristine baseline copy, timeouts, venv; optional Docker with no network | `tools/sandbox.py` |
| Test runner | pytest → structured failures (test, exception, frames) | `tools/test_runner.py` |
| Flaky test detector | Re-runs failing tests; flaky ones are reported, never "fixed" | `tools/flaky.py` |
| Issue → test | Turns a bug report into a failing test (kept only if it really fails) | `tools/repro.py`, `agent/graph.py` |
| Fault localization | Ochiai score per line from per-test coverage | `tools/localize.py` |
| Bug origin finder | `git bisect` with the failing test finds the commit that introduced the bug | `tools/origin.py` |
| Code inspector | AST symbol map, picks the relevant functions (one hop in the call graph) | `tools/inspector.py` |
| Bug list (scan first) | Groups failing tests into distinct bugs pinned to file:line; every model claim is checked against the repo | `tools/bugs.py`, `agent/graph.py` |
| Test selection | Big suites: related tests while searching, full suite on the chosen fix | `tools/selection.py` |
| Hypotheses + probes | 2–3 root causes, each tested by a probe script in the sandbox (confirmed / rejected) | `agent/graph.py`, `tools/probe.py` |
| Best-of-N fixes | N candidate fixes tested in parallel worktrees (LangGraph `Send`), best one picked | `agent/graph.py` |
| Guardrails | No test edits, no skip/xfail, no repeated patch, size limit, hard-coding warning, no regressions, no new lint errors | `tools/guardrails.py` |
| Self-correction | Reflection notes between attempts, adaptive budget, stops when stuck, spots contradicting tests | `agent/graph.py` |
| Impact analysis | Old vs new function on hundreds of generated inputs: outputs changed, crashes fixed, new crashes | `tools/impact.py` |
| Regression test | Writes a test and keeps it only if it fails on the old code and passes on the fix | `tools/repro.py` |
| Mutation check | Puts small bugs in the fixed lines; did the tests catch them? | `tools/mutation.py` |
| Report + confidence | Root cause, evidence, diff, proof, cost, confidence with reasons | `report.py` |
| Human approval + PR | LangGraph `interrupt`; commit, `.patch`, or GitHub PR | `agent/graph.py`, `tools/github_pr.py` |
| Web app | Guided flow (pick a project, watch the 5 stages, review the proof), Approve / Reject / Retry | `web/server.py`, `web/static/` |
| GitHub Action bot | On a failing PR, comments a suggested fix | `ci.py`, `examples/github-action/codeguardian.yml` |
| Free LLM client | Gemini 3.8 Flash (free tier), Groq gpt-oss-120b and Ollama fallbacks, token tracking | `llm.py` |

## Evaluation

```bash
git clone https://github.com/jkoppel/QuixBugs
python -m pip install -e '.[eval]'
python eval/quixbugs.py --quixbugs QuixBugs --out eval/cases/quixbugs                 # 40 cases
python eval/run_eval.py --cases eval/cases/quixbugs --limit 10 --configs full baseline
python eval/run_eval.py --cases eval/cases/faculty --configs full baseline              # faculty set
python eval/run_eval.py --cases eval/cases/quixbugs --limit 10 \
       --configs full no_localize no_probes single_candidate single_try baseline        # ablations
```

**Real bugs (BugsInPy).** `eval/bugsinpy.py` turns bugs that were fixed in real open-source projects
(thefuck, tqdm, ...) into cases: the whole project at the buggy commit, the bug-revealing test, and the
developers' own fix as ground truth. It keeps only bugs that reproduce on your Python (these 2019–2020
projects need Python 3.10 or 3.11). For these cases the results also say whether the bug list pointed at
the file and line the developers fixed.

```bash
git clone https://github.com/soarsmu/BugsInPy
python eval/bugsinpy.py --bugsinpy BugsInPy --projects thefuck tqdm --install-deps   # → eval/cases/bugsinpy
python eval/run_eval.py --cases eval/cases/bugsinpy --configs scan --no-model        # localization only
python eval/run_eval.py --cases eval/cases/bugsinpy --configs scan full baseline     # with a model
```

Each run writes `eval/results/<time>/results.csv`, `summary.md` and `fix_rate.png`. `baseline` is one LLM
call with the errors and source files (no tools, no loop). Free tiers have daily caps, so use `--limit`.

`examples/` has projects for every behaviour: `shop` (multi-file bugs), `issue_demo` (bug report, no
failing test), `unsolvable_missing_dep` (must stop at once) and `conflicting_tests` (must report the contradiction).

## Docker sandbox (optional)

```bash
docker build -f Dockerfile.sandbox -t codeguardian-sandbox .
echo "CG_DOCKER_IMAGE=codeguardian-sandbox" >> .env
```

Every test run, probe and impact check then runs in a container with no network, 1 CPU and 1 GB of memory.

## GitHub Action bot

Copy `examples/github-action/codeguardian.yml` into `.github/workflows/` of any repo and add a
`GEMINI_API_KEY` secret. When tests fail on a pull request, CodeGuardian comments the root cause, the
suggested patch and the full report. It never pushes code from CI.

## Design notes

- **SEARCH/REPLACE edits instead of unified diffs.** Models often write diffs that don't apply; exact text
  blocks are much more reliable. The real `git diff` is computed afterwards, hashed and reviewed.
- **Best-of-N uses git worktrees**, so candidates are tested in parallel without touching each other.
- **Impact analysis** seeds Hypothesis with the module's constants (and ±1), because bugs sit at boundaries.
- **The lint guard only blocks real bugs** (syntax errors, undefined names), the same rule set as GitHub's
  Python CI template. Style issues never block a fix.
- **pytest is pinned to the project folder** (`--rootdir`, `--confcutdir`), so config files in parent
  folders can't change how tests are found.
- Tested on Linux. macOS should work the same; on Windows use WSL (per-call timeouts in impact analysis
  rely on Unix signals).
- Limits: impact analysis compares top-level functions only; the hard-coding check warns but doesn't block;
  git bisect needs the project's own git history.
