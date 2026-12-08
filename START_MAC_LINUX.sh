#!/usr/bin/env bash
# Usage: bash START_MAC_LINUX.sh [--setup]   (--setup forces dependency reinstall)
cd "$(dirname "$0")" || exit 1
VPY=".venv/bin/python"
STAMP=".venv/requirements.installed"

if [ ! -x "$VPY" ]; then
  PYCMD=""
  for c in python3 python; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys;sys.exit(0 if sys.version_info>=(3,11) else 1)' >/dev/null 2>&1; then PYCMD="$c"; break; fi
  done
  if [ -z "$PYCMD" ]; then
    echo "ERROR: Python 3.11 or newer was not found. Install it (python.org or your package manager) and run again." >&2; exit 1
  fi
  echo "Creating virtual environment in .venv ..."
  "$PYCMD" -m venv .venv || { echo "ERROR: could not create .venv (on Debian/Ubuntu install the python3-venv package)." >&2; exit 1; }
fi

if [ "$1" = "--setup" ] || [ ! -f "$STAMP" ] || ! cmp -s requirements.txt "$STAMP"; then
  echo "Installing dependencies (internet required the first time) ..."
  "$VPY" -m pip install -r requirements.txt || { echo "ERROR: dependency installation failed. Check your internet connection and run again, or run: bash START_MAC_LINUX.sh --setup" >&2; exit 1; }
  cp requirements.txt "$STAMP"
fi

exec "$VPY" app.py
