"""One-click launcher for local SQLite survey server + Cloudflare Quick Tunnel public HTTPS link."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from pathlib import Path
from typing import Optional

from .survey_server import (
    DEFAULT_DB_PATH,
    DEFAULT_OUTPUT_DIR,
    DEFAULT_SURVEY_DIR,
    PROJECT_ROOT,
    create_server,
)

PID_FILE = PROJECT_ROOT / ".cache" / "survey_pids.json"


def _kill_pid(pid: int) -> None:
    if pid <= 0 or pid == os.getpid():
        return
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except Exception:
        pass


def _save_pids(server_pid: int, tunnel_pid: Optional[int] = None) -> None:
    try:
        PID_FILE.parent.mkdir(parents=True, exist_ok=True)
        PID_FILE.write_text(
            json.dumps({"server_pid": server_pid, "tunnel_pid": tunnel_pid}),
            encoding="utf-8",
        )
    except Exception:
        pass


def _kill_previous_survey_processes() -> None:
    """Terminate any leftover survey server or quick-tunnel cloudflared from previous runs."""
    killed_any = False
    my_pid = os.getpid()
    parent_pid = os.getppid()
    safe_pids = {my_pid, parent_pid}

    # 1. Kill PIDs recorded by previous launch
    if PID_FILE.exists():
        try:
            prev = json.loads(PID_FILE.read_text(encoding="utf-8"))
            for key in ("tunnel_pid", "server_pid"):
                pid = int(prev.get(key) or 0)
                if pid and pid not in safe_pids:
                    _kill_pid(pid)
                    killed_any = True
        except Exception:
            pass

    # 2. Scan for any stray survey python / er-survey-cf-* cloudflared processes
    # Exclude both current PID and parent PID (.venv\Scripts\python.exe stub on Windows!)
    ps_cmd = (
        f"Get-CimInstance Win32_Process | Where-Object {{ "
        f"$_.ProcessId -ne {my_pid} -and $_.ProcessId -ne {parent_pid} -and "
        f"($_.Name -in @('python.exe','pythonw.exe','cloudflared.exe')) -and "
        f"(($_.CommandLine -like '*run_public_survey*') -or "
        f"($_.CommandLine -like '*survey_server*') -or "
        f"($_.CommandLine -like '*er-survey-cf-*')) "
        f"}} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; $_.ProcessId }}"
    )
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=6,
        )
        pids = [x.strip() for x in (res.stdout or "").splitlines() if x.strip().isdigit()]
        if pids:
            killed_any = True
    except Exception:
        pass

    if killed_any:
        print("[cleanup] 기존 실행 중이던 설문 서버/터널 프로세스를 정리했습니다.")
        time.sleep(0.4)


def _find_cloudflared() -> Optional[str]:
    found = shutil.which("cloudflared")
    if found:
        return found
    for cand in [
        r"C:\Program Files (x86)\cloudflared\cloudflared.exe",
        r"C:\Program Files\cloudflared\cloudflared.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\cloudflared\cloudflared.exe"),
    ]:
        if os.path.exists(cand):
            return cand
    return None


def _get_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"


def _pick_port(preferred: int) -> int:
    for p in [preferred] + list(range(preferred + 1, preferred + 20)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("0.0.0.0", p))
                return p
            except OSError:
                continue
    return preferred


def _copy_to_clipboard(text: str) -> bool:
    try:
        subprocess.run(["clip"], input=text.encode("utf-8"), check=True)
        return True
    except Exception:
        return False


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Start local SQLite emoji survey server and expose a public HTTPS share link via Cloudflare Tunnel."
    )
    parser.add_argument("--bind", default="0.0.0.0", help="Bind address (default: 0.0.0.0 for LAN admin sync)")
    parser.add_argument("--port", type=int, default=8080, help="Local port (default: 8080)")
    parser.add_argument("--local-only", action="store_true", help="Do not start Cloudflare Tunnel (local admin/preview only)")
    parser.add_argument("--no-browser", action="store_true", help="Do not automatically open the admin dashboard")
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH), help="SQLite DB file path")
    args = parser.parse_args(argv)

    _kill_previous_survey_processes()
    _save_pids(os.getpid(), None)

    port = _pick_port(args.port)
    db_path = Path(args.db).resolve()
    lan_ip = _get_lan_ip()
    live_public_url: dict[str, Optional[str]] = {"url": None}

    srv = create_server(
        host=args.bind,
        port=port,
        survey_dir=DEFAULT_SURVEY_DIR,
        output_dir=DEFAULT_OUTPUT_DIR,
        db_path=db_path,
        allow_lan_admin=True,
        public_url_provider=lambda: live_public_url["url"],
    )
    srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
    srv_thread.start()

    local_url = f"http://127.0.0.1:{port}"
    admin_url = f"http://127.0.0.1:{port}/admin"
    lan_admin_url = f"http://{lan_ip}:{port}/admin"

    if args.local_only:
        print("=" * 68)
        print("  로컬 전용 모드 실행 중 (외부 터널 없음)")
        print(f"  설문 페이지      : {local_url}")
        print(f"  관리자 대시보드  : {admin_url}")
        print(f"  같은 LAN 접속    : {lan_admin_url}")
        print(f"  SQLite DB 경로   : {db_path}")
        print("  종료하려면 Ctrl+C 를 누르세요.")
        print("=" * 68)
        if not args.no_browser:
            webbrowser.open(admin_url)
        try:
            while True:
                time.sleep(1.0)
        except KeyboardInterrupt:
            print("\n[stop] 서버를 종료합니다...")
        finally:
            try:
                PID_FILE.unlink(missing_ok=True)
            except OSError:
                pass
            srv.shutdown()
            srv.server_close()
        return 0

    cf_exe = _find_cloudflared()
    if not cf_exe:
        print("[error] cloudflared.exe 를 찾을 수 없습니다.")
        print("        설치 명령: winget install Cloudflare.cloudflared")
        print(f"        (로컬 접속은 현재 가능: {local_url})")
        srv.shutdown()
        srv.server_close()
        return 1

    print(f"[server] 설문 서버 시작됨: {local_url} (LAN: http://{lan_ip}:{port})")

    # Pass an empty temp config so any existing ~/.cloudflared/config.yml never conflicts with Quick Tunnel
    tmp_cfg_fd, tmp_cfg_path = tempfile.mkstemp(prefix="er-survey-cf-", suffix=".yml")
    os.close(tmp_cfg_fd)

    url_re = re.compile(r"(https://[a-zA-Z0-9-]+\.trycloudflare\.com)")
    max_consecutive_failures = 8
    exit_code = 0
    cf_proc: Optional[subprocess.Popen[str]] = None
    opened_browser = False

    try:
        consecutive_failures = 0
        while True:
            if consecutive_failures == 0:
                print(f"[tunnel] Cloudflare Quick Tunnel 연결 중... ({cf_exe})")
            else:
                wait_s = min(20, consecutive_failures * 3)
                print(
                    f"[tunnel] trycloudflare 일시 응답 오류 — {wait_s}초 후 자동 재시도 "
                    f"({consecutive_failures + 1}/{max_consecutive_failures})..."
                )
                time.sleep(wait_s)

            cmd = [cf_exe, "--config", tmp_cfg_path, "tunnel", "--url", local_url, "--no-autoupdate"]
            if consecutive_failures >= 2:
                cmd.extend(["--protocol", "http2"])

            cf_proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            _save_pids(os.getpid(), cf_proc.pid)

            public_url: Optional[str] = None
            assert cf_proc.stdout is not None
            for line in cf_proc.stdout:
                m = url_re.search(line)
                if m and public_url is None:
                    public_url = m.group(1)
                    live_public_url["url"] = public_url
                    consecutive_failures = 0
                    copied = _copy_to_clipboard(public_url)
                    print()
                    print("=" * 68)
                    print("  설문 서버가 외부 공개 링크로 열렸습니다! (24시간 자동 재연결 지원)")
                    print()
                    print("  ▶ 외부 공유 링크 (다른 사람에게 전달):")
                    print(f"      {public_url}" + ("   [클립보드 복사됨]" if copied else ""))
                    print()
                    print("  ▶ 관리자 집계 대시보드 (외부 터널에서는 403 자동 차단):")
                    print(f"      이 PC : {admin_url}")
                    print(f"      LAN   : {lan_admin_url}")
                    print()
                    print("  ▶ 다른 PC(데스크톱)에서 실시간 DB 동기화 연결 주소:")
                    print(f"      http://{lan_ip}:{port}")
                    print()
                    print("  ▶ 집계 SQLite DB 저장 위치:")
                    print(f"      {db_path}")
                    print()
                    print("  ※ 이 창이 열려 있는 동안 링크 접속 및 실시간 DB 집계가 유지됩니다.")
                    print("  ※ 종료하려면 이 창을 닫거나 Ctrl+C 를 누르세요.")
                    print("=" * 68)
                    print()
                    if not args.no_browser and not opened_browser:
                        opened_browser = True
                        webbrowser.open(admin_url)
                elif "ERR" in line or "failed" in line.lower():
                    low = line.lower()
                    if "context canceled" not in low and "was empty" not in low:
                        print(f"[tunnel] {line.strip()}")

            cf_proc.wait()
            if public_url is not None:
                # 24/7 resilience: tunnel dropped after running — reconnect automatically
                print("[tunnel] 터널 연결이 끊어졌습니다. 5초 후 자동 재연결합니다...")
                consecutive_failures = 0
                time.sleep(5)
                continue

            consecutive_failures += 1
            if consecutive_failures >= max_consecutive_failures:
                print("[error] Cloudflare Quick Tunnel URL 발급에 여러 차례 실패했습니다. 네트워크 상태를 확인 후 다시 시도해 주세요.")
                exit_code = 1
                break
    except KeyboardInterrupt:
        print("\n[stop] 터널 및 로컬 서버를 종료합니다...")
    finally:
        if cf_proc is not None and cf_proc.poll() is None:
            cf_proc.terminate()
            try:
                cf_proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                cf_proc.kill()
        try:
            os.unlink(tmp_cfg_path)
        except OSError:
            pass
        try:
            PID_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        srv.shutdown()
        srv.server_close()

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
