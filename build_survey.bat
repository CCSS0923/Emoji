@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================================
echo   Eternal Return Emoji Survey Builder (Web + Google Form)
echo ============================================================

if not exist ".venv\Scripts\python.exe" (
    echo [error] .venv not found. Please run run.bat first.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -m src.build_survey %*
set "EXIT_CODE=%ERRORLEVEL%"

echo.
if not "%EXIT_CODE%"=="0" (
    echo [error] Survey build failed ^(exit code %EXIT_CODE%^).
) else (
    echo [ok] Survey built at "%~dp0survey"
    echo      - Public link + DB : start_survey.bat
    echo      - Local admin only : admin_dashboard.bat
    echo      - Survey settings  : survey\config.js
)

if "%~1"=="" (
    set "_CMDL=!cmdcmdline!"
    if not "!_CMDL:/c ""=!"=="!_CMDL!" pause
)

exit /b %EXIT_CODE%
