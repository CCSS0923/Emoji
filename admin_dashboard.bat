@echo off
chcp 65001 >nul
cd /d "%~dp0"
".venv\Scripts\python.exe" -u -m src.run_public_survey --local-only %*
if errorlevel 1 pause
