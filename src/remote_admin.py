"""Desktop PC Remote Admin Console with real-time SQLite DB sync from a LAN Laptop server."""

from __future__ import annotations

import argparse
import json
import os
import socket
import sqlite3
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Optional

from .survey_server import (
    DEFAULT_OUTPUT_DIR,
    DEFAULT_SURVEY_DIR,
    PROJECT_ROOT,
    create_server,
)


REMOTE_CFG_PATH = PROJECT_ROOT / "remote_admin.json"
SYNCED_DB_PATH = PROJECT_ROOT / "data" / "survey_synced.db"


def _normalize_remote_url(raw: str) -> str:
    s = raw.strip().rstrip("/")
    if not s:
        return ""
    if not s.startswith(("http://", "https://")):
        s = "http://" + s
    # Append default :8080 if no explicit port
    without_scheme = s.split("://", 1)[1]
    host_part = without_scheme.split("/", 1)[0]
    if ":" not in host_part:
        s = s + ":8080"
    return s


def _pick_port(preferred: int) -> int:
    for p in [preferred] + list(range(preferred + 1, preferred + 20)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    return preferred


class RemoteDBSyncer:
    """Periodically pulls atomic SQLite snapshots from the Laptop server into a local SQLite DB."""

    def __init__(self, remote_url: str, local_db: Path, interval_sec: int = 5) -> None:
        self.remote_url = remote_url.rstrip("/")
        self.local_db = local_db
        self.interval_sec = max(2, interval_sec)
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._status: dict[str, Any] = {
            "remote_url": self.remote_url,
            "ok": False,
            "last_sync_at": None,
            "last_error": "최초 동기화 대기 중...",
            "interval_sec": self.interval_sec,
            "public_url": None,
        }
        self.local_db.parent.mkdir(parents=True, exist_ok=True)

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._status)

    def get_public_url(self) -> Optional[str]:
        with self._lock:
            return self._status.get("public_url")

    def _fetch_remote_public_url(self) -> Optional[str]:
        url = f"{self.remote_url}/api/admin/info"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "ER-Emoji-RemoteAdmin/1.0"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                info = json.loads(resp.read().decode("utf-8"))
                return info.get("public_url") or None
        except Exception:
            return None

    def _sync_custom_assets(self, db_path: Path) -> int:
        """Download any custom emoji image files referenced in db_path that are missing locally."""
        if not db_path.exists():
            return 0
        paths_to_check: list[str] = []
        try:
            conn = sqlite3.connect(str(db_path), timeout=10.0)
            try:
                rows = conn.execute(
                    "SELECT file_path, thumb_path, discord_path FROM custom_emojis"
                ).fetchall()
                for fp, tp, dp in rows:
                    for rel in (fp, tp, dp):
                        if rel and isinstance(rel, str):
                            clean = rel.lstrip("/")
                            if clean.startswith("assets/custom/"):
                                paths_to_check.append(clean)
            finally:
                conn.close()
        except sqlite3.OperationalError:
            # Table may not exist yet on older DBs
            return 0

        downloaded = 0
        survey_root = DEFAULT_SURVEY_DIR.resolve()
        for rel in dict.fromkeys(paths_to_check):
            dest = (survey_root / rel).resolve()
            if not str(dest).startswith(str(survey_root)):
                continue
            if dest.exists() and dest.stat().st_size > 0:
                continue
            try:
                url = f"{self.remote_url}/{urllib.parse.quote(rel, safe='/')}"
                req = urllib.request.Request(url, headers={"User-Agent": "ER-Emoji-RemoteAdmin/1.0"})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    blob = resp.read()
                if blob:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    tmp_dest = dest.with_suffix(dest.suffix + ".tmp")
                    tmp_dest.write_bytes(blob)
                    tmp_dest.replace(dest)
                    downloaded += 1
            except Exception as e:
                print(f"[sync] 커스텀 이미지 동기화 실패 ({rel}): {e}")
        if downloaded:
            print(f"[sync] 노트북에서 신규 커스텀 이모지 이미지 {downloaded}개 동기화 완료")
        return downloaded

    def sync_once(self) -> dict[str, Any]:
        url = f"{self.remote_url}/api/admin/export/db"
        tmp_fd, tmp_path = tempfile.mkstemp(prefix="er-sync-in-", suffix=".db")
        os.close(tmp_fd)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "ER-Emoji-RemoteAdmin/1.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = resp.read()
            if not data.startswith(b"SQLite format 3\x00"):
                raise ValueError("응답이 유효한 SQLite DB 형식이 아닙니다.")
            Path(tmp_path).write_bytes(data)

            # Download any missing custom emoji images BEFORE committing DB snapshot (prevents 404 race)
            self._sync_custom_assets(Path(tmp_path))

            pub_url = self._fetch_remote_public_url()

            # Use SQLite online backup API into local_db so active readers never hit file lock errors
            prev_pub = None
            with self._lock:
                prev_pub = self._status.get("public_url")
                src = sqlite3.connect(tmp_path)
                dst = sqlite3.connect(str(self.local_db), timeout=15.0)
                try:
                    dst.execute("PRAGMA journal_mode=WAL;")
                    src.backup(dst)
                finally:
                    dst.close()
                    src.close()
                now = time.strftime("%Y-%m-%d %H:%M:%S")
                self._status.update(
                    {
                        "ok": True,
                        "last_sync_at": now,
                        "last_error": None,
                        "public_url": pub_url if pub_url is not None else prev_pub,
                    }
                )
            if pub_url and pub_url != prev_pub and prev_pub is not None:
                print(f"[sync] 노트북 외부 공유 링크가 갱신되었습니다: {pub_url}")
            return self.get_status()
        except Exception as e:
            with self._lock:
                self._status.update(
                    {
                        "ok": False,
                        "last_error": str(e),
                    }
                )
            return self.get_status()
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    def fetch_missing_asset(self, rel: str) -> bool:
        """On-demand download of a single missing survey asset (assets/...) from the Laptop server."""
        clean = rel.lstrip("/").replace("\\", "/")
        if not clean.startswith("assets/") or ".." in clean.split("/"):
            return False
        survey_root = DEFAULT_SURVEY_DIR.resolve()
        dest = (survey_root / clean).resolve()
        if not str(dest).startswith(str(survey_root)):
            return False
        if dest.exists() and dest.stat().st_size > 0:
            return True
        now = time.monotonic()
        with self._lock:
            neg = getattr(self, "_asset_miss_cache", None)
            if neg is None:
                neg = {}
                self._asset_miss_cache = neg
            if now - neg.get(clean, -1e9) < 15.0:
                return False
        try:
            url = f"{self.remote_url}/{urllib.parse.quote(clean, safe='/')}"
            req = urllib.request.Request(url, headers={"User-Agent": "ER-Emoji-RemoteAdmin/1.0"})
            with urllib.request.urlopen(req, timeout=6) as resp:
                blob = resp.read()
            if not blob:
                raise ValueError("empty")
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp_dest = dest.with_name(dest.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
            tmp_dest.write_bytes(blob)
            tmp_dest.replace(dest)
            print(f"[sync] 누락된 이미지 즉시 동기화: {clean}")
            return True
        except Exception:
            with self._lock:
                self._asset_miss_cache[clean] = now
            return False

    def forward_delete(self, sub_id: int) -> bool:
        url = f"{self.remote_url}/api/admin/submission/{sub_id}"
        try:
            req = urllib.request.Request(url, method="DELETE")
            with urllib.request.urlopen(req, timeout=8) as resp:
                ok = resp.status == 200
            if ok:
                self.sync_once()
            return ok
        except Exception as e:
            print(f"[sync] 원격 삭제 실패 (#{sub_id}): {e}")
            return False

    def forward_delete_custom(self, emoji_id: str) -> bool:
        url = f"{self.remote_url}/api/admin/custom-emoji/{urllib.parse.quote(emoji_id, safe='')}"
        try:
            req = urllib.request.Request(url, method="DELETE")
            with urllib.request.urlopen(req, timeout=8) as resp:
                ok = resp.status == 200
            if ok:
                self.sync_once()
            return ok
        except Exception as e:
            print(f"[sync] 원격 커스텀 이모지 삭제 실패 ({emoji_id}): {e}")
            return False

    def start_background(self) -> threading.Thread:
        def loop() -> None:
            last_printed_pub = self.get_public_url()
            while not self._stop_evt.is_set():
                st = self.sync_once()
                if not st["ok"]:
                    print(f"[sync] 연결 대기 ({self.remote_url}): {st['last_error']}")
                else:
                    cur_pub = st.get("public_url")
                    if cur_pub and cur_pub != last_printed_pub:
                        last_printed_pub = cur_pub
                        print(f"[sync] ▶ 현재 외부 공유 링크: {cur_pub}")
                self._stop_evt.wait(self.interval_sec)

        t = threading.Thread(target=loop, daemon=True)
        t.start()
        return t

    def stop(self) -> None:
        self._stop_evt.set()


def _resolve_remote_url(cli_remote: Optional[str], reset: bool) -> str:
    if cli_remote:
        url = _normalize_remote_url(cli_remote)
        REMOTE_CFG_PATH.write_text(json.dumps({"remote_url": url}, indent=2), encoding="utf-8")
        return url

    if not reset and REMOTE_CFG_PATH.exists():
        try:
            cfg = json.loads(REMOTE_CFG_PATH.read_text(encoding="utf-8"))
            if cfg.get("remote_url"):
                return _normalize_remote_url(cfg["remote_url"])
        except Exception:
            pass

    print("=" * 68)
    print("  노트북(24시간 설문 서버)의 내부 LAN IP 주소를 입력하세요.")
    print("  (노트북에서 start_survey.bat 실행 시 표시되는 'LAN' 주소입니다)")
    print("  예시: 192.168.0.15  또는  http://192.168.0.15:8080")
    print("=" * 68)
    raw = input("  노트북 주소 > ").strip()
    url = _normalize_remote_url(raw)
    if not url:
        raise ValueError("노트북 주소가 입력되지 않았습니다.")
    REMOTE_CFG_PATH.write_text(json.dumps({"remote_url": url}, indent=2), encoding="utf-8")
    return url


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Open local Admin Console on Desktop PC synced in real time with Laptop survey DB."
    )
    parser.add_argument("--remote", default=None, help="Laptop LAN URL (e.g. 192.168.0.15 or http://192.168.0.15:8080)")
    parser.add_argument("--port", type=int, default=8081, help="Local admin console port (default: 8081)")
    parser.add_argument("--interval", type=int, default=5, help="DB sync interval in seconds (default: 5)")
    parser.add_argument("--reset", action="store_true", help="Re-enter saved Laptop IP address")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")
    args = parser.parse_args(argv)

    remote_url = _resolve_remote_url(args.remote, args.reset)
    port = _pick_port(args.port)

    syncer = RemoteDBSyncer(remote_url=remote_url, local_db=SYNCED_DB_PATH, interval_sec=args.interval)
    print(f"[sync] 노트북 서버({remote_url})에서 초기 DB 동기화 시도 중...")
    first = syncer.sync_once()
    if first["ok"]:
        print(f"[sync] 초기 동기화 성공! ({first['last_sync_at']})")
    else:
        print(f"[sync] 초기 연결 실패 ({first['last_error']}) — 백그라운드에서 {args.interval}초마다 자동 재시도합니다.")

    syncer.start_background()

    srv = create_server(
        host="127.0.0.1",
        port=port,
        survey_dir=DEFAULT_SURVEY_DIR,
        output_dir=DEFAULT_OUTPUT_DIR,
        db_path=SYNCED_DB_PATH,
        allow_lan_admin=False,
        public_url_provider=syncer.get_public_url,
        sync_status_provider=syncer.get_status,
        sync_now_hook=syncer.sync_once,
        remote_delete_hook=syncer.forward_delete,
        remote_delete_custom_hook=syncer.forward_delete_custom,
        missing_asset_hook=syncer.fetch_missing_asset,
    )
    admin_url = f"http://127.0.0.1:{port}/admin"
    pub_url = syncer.get_public_url()

    print()
    print("=" * 68)
    print("  데스크톱 원격 관리자 콘솔 실행 중 (실시간 DB 동기화)")
    print(f"  ▶ 외부 공유 링크   : {pub_url or '(노트북 터널 확인 중...)'}")
    print(f"  ▶ 관리자 대시보드  : {admin_url}")
    print(f"  ▶ 연결된 노트북    : {remote_url}")
    print(f"  ▶ 로컬 동기화 DB   : {SYNCED_DB_PATH}")
    print("  ▶ 원본 PNG/GIF ZIP : 이 PC의 output/ 고화질 원본으로 즉시 생성 가능")
    print("  ※ 노트북 IP를 바꾸려면: remote_admin.bat --reset")
    print("  ※ 종료하려면 Ctrl+C 를 누르세요.")
    print("=" * 68)

    if not args.no_browser:
        webbrowser.open(admin_url)

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[stop] 원격 관리자 콘솔을 종료합니다...")
    finally:
        syncer.stop()
        srv.shutdown()
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
