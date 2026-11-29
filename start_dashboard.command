#!/bin/bash
# Opens the CodeGuardian web app in your browser. Run setup_mac.command once first.
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv/bin/python ]; then
  echo "Run setup_mac.command first."; read -r -p "Press Enter to close..."; exit 1
fi
source .venv/bin/activate
export PYTHONPATH="$(pwd)${PYTHONPATH:+:$PYTHONPATH}"
pip install -q fastapi uvicorn 2>/dev/null   # in case setup ran before the web app existed
python -m codeguardian.web
