# Faculty bug set

Put each bug case the faculty gives you in its own folder here, e.g.

    eval/cases/faculty/case01/   (source files + tests/ with failing pytest tests)
    eval/cases/faculty/case02/
    ...

Then run:

    python eval/run_eval.py --cases eval/cases/faculty --configs full baseline

If a case uses unittest instead of pytest, it still works: pytest runs unittest tests.
If a case has a requirements.txt, the agent installs it into a per-run virtual environment
(skipped during eval for speed; install the packages once yourself before the eval).
