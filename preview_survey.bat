@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist "survey\index.html" (
    echo [info] survey 폴더가 없어 먼저 빌드합니다...
    call build_survey.bat
    if errorlevel 1 exit /b 1
)

echo ============================================================
echo   로컬 설문조사 미리보기 서버: http://127.0.0.1:8080
echo   종료하려면 이 창을 닫거나 Ctrl+C 를 누르세요.
echo ============================================================
start "" "http://127.0.0.1:8080"
".venv\Scripts\python.exe" -m http.server 8080 --bind 127.0.0.1 --directory survey
