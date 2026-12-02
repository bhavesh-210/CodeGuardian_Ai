#!/bin/bash
# Evaluate CodeGuardian on real bugs from BugsInPy (thefuck, tqdm) with your model.
#   bash eval/run_real_bugs.command            # scan + full agent + one-shot baseline
#   CONFIGS="scan" bash eval/run_real_bugs.command
# Needs GEMINI_API_KEY (or GROQ_API_KEY / OLLAMA_MODEL) in .env. These 2019-2020 projects
# only run on Python 3.10, so this makes its own Python 3.10 environment (.venv310) with uv.
set -e
cd "$(dirname "$0")/.."

if ! command -v uv >/dev/null 2>&1; then
  echo "Installing uv (Python installer)..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi
[ -x .venv310/bin/python ] || uv venv -q --seed --python 3.10 .venv310
PY=.venv310/bin/python
"$PY" -m pip install -q -e '.[test]'

[ -d .bugsinpy ] || git clone -q --depth 1 https://github.com/soarsmu/BugsInPy .bugsinpy
if ! ls eval/cases/bugsinpy/*.json >/dev/null 2>&1; then
  echo "Preparing real bugs (downloads thefuck and tqdm, checks each bug reproduces)..."
  "$PY" eval/bugsinpy.py --bugsinpy .bugsinpy --projects thefuck tqdm --install-deps --clones .bugsinpy_clones \
        --out eval/cases/bugsinpy
fi

# one candidate per attempt keeps a full run inside the free tier's request limits
export CG_CANDIDATES="${CG_CANDIDATES:-1}"
"$PY" eval/run_eval.py --cases eval/cases/bugsinpy --configs ${CONFIGS:-scan full baseline}
echo
echo "Results: the newest folder in eval/results/ (summary.md and results.csv)."
