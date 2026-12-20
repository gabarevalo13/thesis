@echo off
cd /d "%~dp0"

:: 1. Create .venv if it doesn't exist
if not exist "%~dp0.venv\Scripts\python.exe" (
    echo [SETUP] Creating virtual environment...
    python -m venv "%~dp0.venv"
)

:: 2. Install requirements automatically if uvicorn is missing
"%~dp0.venv\Scripts\python.exe" -c "import uvicorn" 2>nul
if errorlevel 1 (
    echo [SETUP] Installing dependencies from backend\requirements.txt...
    "%~dp0.venv\Scripts\python.exe" -m pip install --upgrade pip
    "%~dp0.venv\Scripts\python.exe" -m pip install -r "%~dp0backend\requirements.txt"
)

:: 3. Verify mediamtx.exe exists before launching
if not exist "%~dp0mediamtx\mediamtx.exe" (
    echo [ERROR] mediamtx.exe was not found in "%~dp0mediamtx\"!
    echo Please download the Windows amd64 release from https://github.com and extract mediamtx.exe there.
    pause
    exit /b 1
)

:: 4. Start MediaMTX in its own window
start "MediaMTX (RTMP Server)" cmd /k "cd /d "%~dp0mediamtx" && mediamtx.exe mediamtx.yml"

:: 5. Start DISLOCATE Backend in its own window
start "DISLOCATE Backend" cmd /k "cd /d "%~dp0backend" && "%~dp0.venv\Scripts\python.exe" -m uvicorn server:app --host 0.0.0.0 --port 8000"

:: 6. Wait 3 seconds and open the web UI
timeout /t 3 /nobreak >nul
start http://localhost:8000/ai-capture
