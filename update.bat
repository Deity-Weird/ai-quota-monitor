@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo 正在从 GitHub (Deity-Weird/ai-quota-monitor) 检查并更新...
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" update.py
) else (
    python update.py
)
echo.
pause
