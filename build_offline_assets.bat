@echo off
cd /d "%~dp0"

if not exist "%~dp0.venv\Scripts\python.exe" (
    echo [SETUP] Creating virtual environment...
    python -m venv "%~dp0.venv"
)

"%~dp0.venv\Scripts\python.exe" "%~dp0scripts\setup_offline_assets.py" %*
if errorlevel 1 (
    echo [ERROR] Failed to build offline assets.
    pause
    exit /b 1
)
echo.
echo Offline CSS and fonts compiled successfully!
pause