@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================================
echo   Eternal Return Emoji Extractor (Static PNG + Animated GIF)
echo ============================================================

REM 1. Ensure Python virtual environment exists
if not exist ".venv\Scripts\python.exe" (
    echo [setup] Creating Python virtual environment...
    python -m venv .venv
    if errorlevel 1 (
        echo [error] Failed to create Python venv. Please install Python 3.10+.
        pause
        exit /b 1
    )
    echo [setup] Installing Python dependencies...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [error] Failed to install Python dependencies.
        pause
        exit /b 1
    )
)

REM 2. Ensure Node Spine 4.2 WebGL renderer dependencies exist
if not exist "renderer\node_modules\@esotericsoftware\spine-webgl\dist\iife\spine-webgl.min.js" (
    echo [setup] Installing Spine 4.2 WebGL renderer dependencies...
    pushd renderer
    call npm.cmd install
    if errorlevel 1 (
        popd
        echo [error] Failed to install Node dependencies. Please install Node.js 18+.
        pause
        exit /b 1
    )
    popd
)

REM 3. Run extraction pipeline (pass through any CLI arguments)
".venv\Scripts\python.exe" -m src.main %*
set "EXIT_CODE=%ERRORLEVEL%"

echo.
if not "%EXIT_CODE%"=="0" (
    echo [error] Extraction finished with errors ^(exit code %EXIT_CODE%^).
) else (
    echo [ok] Extraction complete. Output folder: "%~dp0output"
)

REM Pause only when double-clicked from Windows Explorer (no args + /c "" in cmdcmdline)
if "%~1"=="" (
    set "_CMDL=!cmdcmdline!"
    if not "!_CMDL:/c ""=!"=="!_CMDL!" pause
)

exit /b %EXIT_CODE%
