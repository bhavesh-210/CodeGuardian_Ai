#!/bin/bash
# Opens the CodeGuardian web app with Python 3.10, for real bugs from older open-source projects
# (the BugsInPy cases from eval/run_real_bugs.command, e.g. the "Real bug: tqdm" sample).
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv310/bin/python ]; then
  echo "Run eval/run_real_bugs.command once first (it sets up Python 3.10)."; read -r -p "Press Enter to close..."; exit 1
fi
export PYTHONPATH="$(pwd)${PYTHONPATH:+:$PYTHONPATH}"
.venv310/bin/python -m pip install -q fastapi uvicorn 2>/dev/null
.venv310/bin/python -m codeguardian.web
