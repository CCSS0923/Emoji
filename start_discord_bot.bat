@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================================
echo   Eternal Return Emoji Survey - Discord Auto-Sync Bot
echo ============================================================

if not exist ".venv\Scripts\python.exe" (
    echo [setup] Creating Python virtual environment...
    python -m venv .venv
    if errorlevel 1 (
        echo [error] Python 3.10+ not found. Please install Python from python.org.
        pause
        exit /b 1
    )
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
)

".venv\Scripts\python.exe" -c "import discord" >nul 2>nul
if errorlevel 1 (
    echo [setup] Installing discord.py...
    ".venv\Scripts\python.exe" -m pip install "discord.py>=2.4.0"
    if errorlevel 1 (
        echo [error] Failed to install discord.py.
        pause
        exit /b 1
    )
)

".venv\Scripts\python.exe" -u -m src.discord_bot %*
if errorlevel 1 pause
