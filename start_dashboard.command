#!/bin/bash
# Opens the CodeGuardian AI dashboard in your browser. Run setup_mac.command once first.
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv/bin/python ]; then
  echo "Run setup_mac.command first."; read -r -p "Press Enter to close..."; exit 1
fi
source .venv/bin/activate
export PYTHONPATH="$(pwd)${PYTHONPATH:+:$PYTHONPATH}"
echo "Dashboard: http://localhost:8501  (press Ctrl+C here to stop it)"
python -m streamlit run app.py
