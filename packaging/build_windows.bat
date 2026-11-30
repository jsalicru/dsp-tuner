@echo off
rem Builds dist\DSP Tuner\DSP Tuner.exe (run on Windows, e.g. inside Parallels).
cd /d "%~dp0\.."
py -3 -m venv .venv-build || python -m venv .venv-build
.venv-build\Scripts\pip install -q -r requirements.txt pyinstaller
.venv-build\Scripts\pyinstaller --noconfirm --windowed --name "DSP Tuner" --paths . --collect-submodules dsptuner packaging\launcher.py
echo Built "dist\DSP Tuner\DSP Tuner.exe"
