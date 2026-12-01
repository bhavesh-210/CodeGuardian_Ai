# CodeGuardian AI

An autonomous agent that takes a Python project with failing tests (or just a bug report), finds the
bug, fixes it, **proves** the fix, and opens a Pull Request for a human to approve.

Team **Loop De Loop** (Prateek Gupta, Bhavesh Sharma), Agentic AI course, Newton School of Technology.

```
setup → run_tests ──(no failing test + bug report)──► write_issue_test ─┐
            │◄──────────────────────────────────────────────────────────┘
            ▼
        localize (Ochiai + git bisect) → hypothesize → investigate (sandbox probes)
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
| Cost | Paid models | Free tiers: Gemini, with Groq as automatic fallback |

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
```

The CLI pauses before committing: `y` approves, `n` rejects, `r` sends the agent back with your note.
Use **Run tests only** in the dashboard to inspect test results and download the report without a model.
CodeGuardian installs `requirements.txt` and standard Python packages declared by `pyproject.toml` or `setup.py`.
Use `--no-install` if the project's dependencies are already available in the current Python environment.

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
| Free LLM client | Gemini free tier, Groq fallback, token tracking | `llm.py` |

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
