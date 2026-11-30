#!/bin/bash
# Builds "DSP Tuner.app" in dist/ (run on a Mac).
set -e
cd "$(dirname "$0")/.."
python3 -m venv .venv-build
.venv-build/bin/pip install -q -r requirements.txt pyinstaller
.venv-build/bin/pyinstaller --noconfirm --windowed --name "DSP Tuner" \
  --osx-bundle-identifier com.dsptuner.app packaging/launcher.py
echo "Built dist/DSP Tuner.app"
