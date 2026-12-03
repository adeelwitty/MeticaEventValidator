#!/bin/zsh
# Double-click in Finder to start the Metica Event Validator GUI.
# The first run sets up a private Python environment in .venv (needs internet once).
# Keep the Terminal window open while you use the GUI; close it (or press Ctrl-C) to quit.

cd "$(dirname "$0")" || exit 1

if [ ! -x .venv/bin/mev ]; then
  echo "First run: setting up the validator (about a minute)…"
  rm -rf .venv
  if command -v uv >/dev/null 2>&1; then
    uv venv -q .venv && uv pip install -q -e . --python .venv/bin/python
  elif command -v python3 >/dev/null 2>&1 && python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    python3 -m venv .venv && .venv/bin/pip install -q -e .
  else
    echo "Needs Python 3.11 or newer: install it from https://www.python.org/downloads/ (or: brew install uv)"
    false
  fi
  if [ $? -ne 0 ]; then
    echo "Setup failed. Press Return to close."
    read
    exit 1
  fi
fi

exec .venv/bin/mev gui
