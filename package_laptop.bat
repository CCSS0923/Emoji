@echo off
chcp 65001 >nul
cd /d "%~dp0"
".venv\Scripts\python.exe" -m src.build_survey
if errorlevel 1 (
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m src.package_laptop %*
if errorlevel 1 pause
