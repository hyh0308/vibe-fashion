@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Python virtual environment not found.
    echo Create it with: py -3.15 -m venv .venv
    echo Then install dependencies with: .venv\Scripts\python.exe -m pip install -r requirements.txt
    pause
    exit /b 1
)

echo Starting VIBE-FASHION at http://127.0.0.1:5000/
echo Press Ctrl+C to stop the server.
".venv\Scripts\python.exe" "app.py"
if errorlevel 1 (
    echo Server stopped with an error. Check the message above.
    pause
    exit /b 1
)
