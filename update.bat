@echo off
cd /d "%~dp0"

echo [AI Quota Monitor] Checking and updating from GitHub (Deity-Weird/ai-quota-monitor)...
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" update.py
) else (
    python update.py
)
echo.
pause
