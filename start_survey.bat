@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================================
echo   Eternal Return Emoji Survey Server (Public Link + Local DB)
echo ============================================================

if not exist ".venv\Scripts\python.exe" (
    echo [error] .venv not found. Please run run.bat first.
    pause
    exit /b 1
)

if not exist "survey\data\emojis.json" (
    echo [setup] Building survey assets first...
    ".venv\Scripts\python.exe" -m src.build_survey
    if errorlevel 1 (
        pause
        exit /b 1
    )
)

".venv\Scripts\python.exe" -u -m src.run_public_survey %*
if errorlevel 1 pause
