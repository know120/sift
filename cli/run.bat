@echo off
setlocal
cd /d "%~dp0\.."

if not exist ".venv\Scripts\python.exe" (
    echo Creating Python virtual environment...
    python -m venv .venv
    if errorlevel 1 (
        echo Failed to create virtual environment. Make sure Python 3.10+ is installed and on PATH.
        pause
        exit /b 1
    )
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt -r cli/requirements.txt
) else (
    ".venv\Scripts\python.exe" -c "import rich" >nul 2>&1
    if errorlevel 1 (
        echo Installing CLI dependencies (rich) into .venv...
        ".venv\Scripts\python.exe" -m pip install -r cli/requirements.txt
    )
)

".venv\Scripts\python.exe" -m cli %*
