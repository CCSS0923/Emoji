"""Package a standalone, self-contained ZIP for 24/7 hosting on a local Laptop PC."""

from __future__ import annotations

import argparse
import os
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Optional


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ZIP_PATH = PROJECT_ROOT / "er_emoji_survey_laptop.zip"

LAPTOP_REQUIREMENTS = "Pillow>=10.0.0\r\nnumpy>=1.24.0\r\ndiscord.py>=2.4.0\r\n"

LAPTOP_START_BAT = (
    "@echo off\r\n"
    "chcp 65001 >nul\r\n"
    'cd /d "%~dp0"\r\n'
    "\r\n"
    "echo ============================================================\r\n"
    "echo   Eternal Return Emoji Survey 24/7 Server (Laptop Edition)\r\n"
    "echo ============================================================\r\n"
    "\r\n"
    'if not exist ".venv\\Scripts\\python.exe" (\r\n'
    "    echo [setup] Creating Python virtual environment...\r\n"
    "    python -m venv .venv\r\n"
    "    if errorlevel 1 (\r\n"
    "        echo [error] Python 3.10+ not found. Please install Python from python.org.\r\n"
    "        pause\r\n"
    "        exit /b 1\r\n"
    "    )\r\n"
    "    echo [setup] Installing dependencies from requirements.txt...\r\n"
    '    ".venv\\Scripts\\python.exe" -m pip install --upgrade pip\r\n'
    '    ".venv\\Scripts\\python.exe" -m pip install -r requirements.txt\r\n'
    "    if errorlevel 1 (\r\n"
    "        echo [error] Failed to install Python dependencies.\r\n"
    "        pause\r\n"
    "        exit /b 1\r\n"
    "    )\r\n"
    ")\r\n"
    "\r\n"
    "where cloudflared >nul 2>nul\r\n"
    "if errorlevel 1 (\r\n"
    '    if not exist "C:\\Program Files (x86)\\cloudflared\\cloudflared.exe" (\r\n'
    '        if not exist "C:\\Program Files\\cloudflared\\cloudflared.exe" (\r\n'
    "            echo [setup] cloudflared not found. Installing via winget...\r\n"
    "            winget install -e --id Cloudflare.cloudflared --accept-package-agreements --accept-source-agreements\r\n"
    "            if errorlevel 1 (\r\n"
    "                echo [error] Could not install cloudflared automatically.\r\n"
    "                echo         Install manually: winget install Cloudflare.cloudflared\r\n"
    "                pause\r\n"
    "                exit /b 1\r\n"
    "            )\r\n"
    "        )\r\n"
    "    )\r\n"
    ")\r\n"
    "\r\n"
    '".venv\\Scripts\\python.exe" -u -m src.run_public_survey %*\r\n'
    "if errorlevel 1 pause\r\n"
)

LAPTOP_ADMIN_BAT = (
    "@echo off\r\n"
    "chcp 65001 >nul\r\n"
    'cd /d "%~dp0"\r\n'
    '".venv\\Scripts\\python.exe" -u -m src.run_public_survey --local-only %*\r\n'
    "if errorlevel 1 pause\r\n"
)

LAPTOP_FIREWALL_BAT = (
    "@echo off\r\n"
    "chcp 65001 >nul\r\n"
    "echo Opening TCP port 8080 on Private (LAN) network for Desktop PC sync...\r\n"
    'netsh advfirewall firewall delete rule name="ER Emoji Survey LAN 8080" >nul 2>nul\r\n'
    'netsh advfirewall firewall add rule name="ER Emoji Survey LAN 8080" dir=in action=allow protocol=TCP localport=8080 profile=private\r\n'
    "if errorlevel 1 (\r\n"
    "    echo [error] Please right-click open_lan_firewall.bat and choose 'Run as administrator'.\r\n"
    ") else (\r\n"
    "    echo [ok] LAN port 8080 firewall rule added! Your Desktop PC can now sync with this laptop.\r\n"
    ")\r\n"
    "pause\r\n"
)

LAPTOP_README = """====================================================================
  이터널 리턴 이모티콘 설문 24시간 서버 (노트북 배포 패키지)
====================================================================

[필수 조건]
- Windows 10 / 11 + Python 3.10 이상 설치됨 (설치 시 'Add Python to PATH' 체크)
- cloudflared (미설치 시 start_survey.bat 실행 시 winget으로 자동 설치 시도)

[노트북 설정 방법 (최초 1회)]
1. 이 압축 파일을 노트북의 원하는 폴더(예: C:\\er_survey\\)에 압축 해제합니다.
2. 데스크톱 PC에서 실시간 DB 동기화를 받으려면:
   - `open_lan_firewall.bat` 을 **마우스 우클릭 → 관리자 권한으로 실행**해
     내부 공유기(개인 네트워크) 8080 포트 방화벽을 열어줍니다.
   - (참고: 외부 인터넷에서는 방화벽이 열리지 않으며, Cloudflare 터널 경유 시 /admin 접근은 서버 코드에서 403으로 원천 차단됩니다.)
3. `start_survey.bat` 을 더블 클릭합니다.
   - 첫 실행 시 자동으로 `.venv` 생성 및 `requirements.txt`(Pillow, numpy)를 설치합니다.
   - 실행 완료 후 콘솔에 2가지 주소가 표시됩니다:
     1) **외부 공유 링크** (`https://xxxx.trycloudflare.com`) → 설문 참여자들에게 공유
     2) **LAN 동기화 주소** (`http://192.168.x.x:8080`) → 데스크톱 PC 연동용

[데스크톱 PC에서 실시간 관리자 콘솔 & DB 동기화 보기]
1. 데스크톱 PC(`d:\\EMO\\client`)에서 `remote_admin.bat` 을 실행합니다.
2. 노트북 콘솔에 표시된 LAN IP(예: `192.168.0.15`)를 입력하면 자동 저장됩니다.
3. 데스크톱 브라우저에서 `http://127.0.0.1:8081/admin` 이 열리며,
   5초마다 노트북의 SQLite DB를 데스크톱(`data\\survey_synced.db`)으로 자동 백업·동기화합니다.
4. 데스크톱 관리자 페이지에서 `디스코드용 정적100 + 동적100 ZIP (≤256KB)` 버튼을 누르면
   데스크톱에 있는 고화질 원본 `output/` 파일로 디스코드 업로드용 ZIP을 바로 생성할 수 있습니다!

[24시간 구동 팁]
- 노트북 전원 설정에서 '전원 연결 시 절전 모드: 안 함'으로 설정해 두세요.
- Cloudflare Quick Tunnel이 장시간 실행 중 일시 끊기더라도 서버가 5초 후 자동으로 재연결합니다.
- 설문 규칙(최대 선택 수, 제목 등)은 `survey\\config.js` 에서 바로 수정할 수 있습니다.
"""


def _snapshot_sqlite(db_path: Path) -> bytes:
    fd, tmp = tempfile.mkstemp(prefix="er-pkg-db-", suffix=".db")
    os.close(fd)
    try:
        src = sqlite3.connect(str(db_path), timeout=10.0)
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        return Path(tmp).read_bytes()
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def main(argv: Optional[list[str]] = None) -> int:
    t0 = time.time()
    parser = argparse.ArgumentParser(description="Build standalone laptop 24/7 survey server ZIP.")
    parser.add_argument("--out", default=str(DEFAULT_ZIP_PATH), help="Output ZIP file path")
    parser.add_argument("--include-db", action="store_true", default=True, help="Include current data/survey.db snapshot")
    parser.add_argument("--no-db", action="store_true", help="Do not include existing data/survey.db (start fresh)")
    args = parser.parse_args(argv)

    survey_dir = PROJECT_ROOT / "survey"
    if not (survey_dir / "data" / "emojis.json").exists():
        raise FileNotFoundError("survey/data/emojis.json not found. Run build_survey.bat first.")

    out_zip = Path(args.out)
    if not out_zip.is_absolute():
        out_zip = PROJECT_ROOT / out_zip
    out_zip.parent.mkdir(parents=True, exist_ok=True)

    root_prefix = "er_emoji_survey_laptop"
    file_count = 0

    print(f"[package] Building laptop deployment ZIP: {out_zip}")
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        # 1. Core scripts & requirements
        zf.writestr(f"{root_prefix}/requirements.txt", LAPTOP_REQUIREMENTS.encode("ascii"))
        zf.writestr(f"{root_prefix}/start_survey.bat", LAPTOP_START_BAT.encode("ascii"))
        zf.writestr(f"{root_prefix}/admin_dashboard.bat", LAPTOP_ADMIN_BAT.encode("ascii"))
        zf.writestr(f"{root_prefix}/open_lan_firewall.bat", LAPTOP_FIREWALL_BAT.encode("ascii"))
        zf.writestr(f"{root_prefix}/README_LAPTOP.txt", LAPTOP_README.encode("utf-8"))
        file_count += 5

        for src_rel in (
            "src/__init__.py",
            "src/build_survey.py",
            "src/emoji_naming.py",
            "src/survey_server.py",
            "src/run_public_survey.py",
            "src/discord_bot.py",
            "discord_bot.example.json",
            "start_discord_bot.bat",
        ):
            src_file = PROJECT_ROOT / src_rel
            if src_file.exists():
                zf.write(src_file, arcname=f"{root_prefix}/{src_rel}")
                file_count += 1

        # 2. Survey web app & all 1,595 optimized emoji assets (stored uncompressed for already-compressed png/webp for speed!)
        for fpath in sorted(survey_dir.rglob("*")):
            if not fpath.is_file():
                continue
            rel = fpath.relative_to(survey_dir).as_posix()
            if rel.lower() == "google_form_setup.gs":
                continue
            ext = fpath.suffix.lower()
            comp = zipfile.ZIP_STORED if ext in (".png", ".webp", ".gif") else zipfile.ZIP_DEFLATED
            zf.write(fpath, arcname=f"{root_prefix}/survey/{rel}", compress_type=comp)
            file_count += 1

        # 3. Optional current SQLite DB snapshot
        db_path = PROJECT_ROOT / "data" / "survey.db"
        if not args.no_db and db_path.exists():
            snap = _snapshot_sqlite(db_path)
            zf.writestr(f"{root_prefix}/data/survey.db", snap)
            file_count += 1
            print(f"[package] Included SQLite DB snapshot ({len(snap) / 1024:.1f} KB)")

    sz_mb = out_zip.stat().st_size / (1024 * 1024)
    print("=" * 64)
    print(f"[package] Done in {time.time() - t0:.1f}s!")
    print(f"  ZIP file  : {out_zip}")
    print(f"  Files     : {file_count}")
    print(f"  ZIP size  : {sz_mb:.1f} MB")
    print("=" * 64)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
