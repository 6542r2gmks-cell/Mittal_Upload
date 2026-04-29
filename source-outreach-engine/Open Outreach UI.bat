@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo Missing .venv\Scripts\python.exe
  echo Create the virtual environment and install requirements first.
  pause
  exit /b 1
)

call ".venv\Scripts\Activate.bat"
python -m src.cli serve-ui --open-browser
