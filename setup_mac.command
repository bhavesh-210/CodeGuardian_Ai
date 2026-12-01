#!/bin/bash
# CodeGuardian AI - one-click setup for macOS.
# Run:  bash ~/Desktop/codeguardian-ai/setup_mac.command   (or double-click it in Finder)
cd "$(dirname "$0")" || exit 1
ROOT="$(pwd)"
echo "=== CodeGuardian AI setup ==="

fail() {
  printf '\n%s\n' "$1" >&2
  if [ -t 0 ]; then read -r -p "Press Enter to close..."; fi
  exit 1
}

# 1. find Python 3.10 or newer
PY=""
for p in python3.13 python3.12 python3.11 python3.10 python3 /opt/homebrew/bin/python3; do
  if command -v "$p" >/dev/null 2>&1 && "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
    PY="$p"; break
  fi
done
if [ -z "$PY" ]; then
  echo "Python 3.10+ not found. Install it with:  brew install python@3.12"
  echo "(no Homebrew? get it from https://brew.sh) then run this file again."
  read -r -p "Press Enter to close..."; exit 1
fi
echo "Using $($PY --version) at $(command -v $PY)"

# 2. virtual environment + dependencies
if [ ! -x .venv/bin/python ]; then
  "$PY" -m venv .venv || fail "Could not create the virtual environment."
fi
source .venv/bin/activate || fail "Could not activate the virtual environment."
echo "Installing packages (takes 1-3 minutes the first time)..."
python -m pip install -q -r requirements.txt -e '.[test]' || fail "Dependency installation failed."
# macOS + Python 3.13 skips "hidden" .pth files, which breaks editable installs: un-hide them
chflags nohidden .venv/lib/python3*/site-packages/*.pth 2>/dev/null
export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"

# 3. settings file (+ use your local Ollama model if you have one)
[ -f .env ] || cp .env.example .env
grep -q "^OLLAMA_MODEL" .env || printf "\n# Local model with Ollama (free, no key)\nOLLAMA_MODEL=\n" >> .env
if command -v ollama >/dev/null 2>&1 && grep -q "^OLLAMA_MODEL=$" .env; then
  MODELS="$(ollama list 2>/dev/null | awk 'NR>1 {print $1}')"
  MODEL="$(echo "$MODELS" | grep -m1 coder)"          # prefer a coding model
  [ -z "$MODEL" ] && MODEL="$(echo "$MODELS" | grep -m1 -E 'qwen|llama|deepseek')"
  if [ -n "$MODEL" ]; then
    sed -i '' "s|^OLLAMA_MODEL=$|OLLAMA_MODEL=$MODEL|" .env
    echo "Found Ollama model $MODEL - set OLLAMA_MODEL in .env"
  fi
fi

# 4. run the test suite and the offline demo
echo; echo "=== Running tests (about 1 minute) ==="
python -m pytest -q || fail "The test suite failed. See the pytest output above."
echo; echo "=== Offline demo on examples/shop ==="
python -m codeguardian.cli examples/shop --demo --no-install --auto-approve || fail "The offline demo failed."

echo
echo "=== Setup done ==="
echo "Next:"
echo "  - Web app:        bash \"$ROOT/start_dashboard.command\""
echo "  - Command line:   bash \"$ROOT/run.command\" examples/shop"
echo "  - LLM: uses the providers set in .env (Gemini key, Groq key, or OLLAMA_MODEL for a local model)"
if [ -t 0 ]; then read -r -p "Press Enter to close..."; fi
