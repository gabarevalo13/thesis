@echo off
cd /d "%~dp0"

if not exist "%~dp0.venv\Scripts\python.exe" (
    echo [SETUP] Creating virtual environment...
    python -m venv "%~dp0.venv"
)

"%~dp0.venv\Scripts\python.exe" "%~dp0scripts\download_offline_map.py" %*
if errorlevel 1 (
    echo [ERROR] Offline map download failed.
    pause
    exit /b 1
)
echo.
echo Offline Leaflet and Subic Ilaya tiles are ready!
pause