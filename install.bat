@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [1/4] Checking Python...
python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python 3.9+ not found. Please install Python first: https://www.python.org/
    pause
    exit /b 1
)

echo [2/4] Creating virtual environment (.venv)...
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv
)

echo [3/4] Installing dependencies...
".venv\Scripts\pip.exe" install --quiet -r requirements.txt

echo [4/4] Creating Desktop shortcut and Startup auto-watcher...
".venv\Scripts\python.exe" setup_shortcuts.py

echo.
echo [DONE] Installation complete! Launching AI Quota Monitor...
start "" ".venv\Scripts\pythonw.exe" main.py
start "" ".venv\Scripts\pythonw.exe" watcher.py
timeout /t 2 >nul
