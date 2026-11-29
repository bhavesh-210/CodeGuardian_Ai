#!/bin/bash
# Run CodeGuardian from the command line, e.g.
#   bash run.command examples/shop
#   bash run.command examples/shop --fast
#   bash run.command examples/issue_demo --issue-file examples/issue_demo/ISSUE.md
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv/bin/python ]; then
  echo "Run setup_mac.command first."; exit 1
fi
source .venv/bin/activate
export PYTHONPATH="$(pwd)${PYTHONPATH:+:$PYTHONPATH}"
python -m codeguardian.cli "${@:-examples/shop}"
