#!/bin/bash
# Double-click to run DSP Tuner from source on macOS (first run installs what it needs).
cd "$(dirname "$0")/.."
if [ ! -d .venv ]; then
  python3 -m venv .venv || { echo "Install Python 3 from python.org first"; read; exit 1; }
  .venv/bin/pip install -q -r requirements.txt
fi
exec .venv/bin/python -m dsptuner
