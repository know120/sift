@echo off
setlocal
cd /d "%~dp0\.."

if not exist ".venv\Scripts\python.exe" (
    echo Creating Python virtual environment... 1>&2
    python -m venv .venv 1>&2
    if errorlevel 1 (
        echo Failed to create virtual environment. Make sure Python 3.10+ is installed and on PATH. 1>&2
        exit /b 1
    )
    ".venv\Scripts\python.exe" -m pip install --upgrade pip 1>&2
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt 1>&2
)

".venv\Scripts\python.exe" mcp\server.py %*
