@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================================
echo   Desktop Remote Admin Console (Live Sync from Laptop DB)
echo ============================================================
".venv\Scripts\python.exe" -u -m src.remote_admin %*
if errorlevel 1 pause
