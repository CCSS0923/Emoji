"""Self-hosted Emoji Survey HTTP Server with local SQLite DB & local-only Admin Dashboard."""

from __future__ import annotations

import argparse
import base64
import csv
import gzip
import hashlib
import io
import ipaddress
import json
import mimetypes
import os
import re
import sqlite3
import tempfile
import threading
import time
import urllib.parse
import zipfile
from collections import OrderedDict, defaultdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np
from PIL import Image

from .emoji_naming import SLUG_RE, extract_ko_name, validate_custom_emoji_fields

MAX_CUSTOM_RAW_BYTES = 50 * 1024 * 1024  # 50 MB OOM-safe raw image limit
MAX_CUSTOM_JSON_BYTES = 70 * 1024 * 1024  # 70 MB JSON fallback limit
MAX_CUSTOM_FRAMES = 180
MAX_CUSTOM_PIXELS = 12000 * 12000  # 144 MP OOM-safe guard
DISCORD_EMOJI_SIZE = 128
DISCORD_MAX_BYTES = 250 * 1024  # Strictly under Discord's 256 KB (262,144 B) limit


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SURVEY_DIR = PROJECT_ROOT / "survey"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "output"
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "survey.db"

MIME_MAP = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}


class SurveyDB:
    """Thread-safe SQLite WAL database for emoji survey votes and custom uploaded emojis."""

    def __init__(
        self,
        db_path: Path,
        emoji_meta: dict[str, dict[str, Any]],
        builtin_hashes: Optional[dict[str, str]] = None,
    ) -> None:
        self.db_path = db_path
        self.emoji_meta = emoji_meta
        self.builtin_hashes: dict[str, str] = dict(builtin_hashes or {})
        self._lock = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self._load_custom_emojis_into_meta()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS submissions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    submitted_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    voter_token TEXT NOT NULL UNIQUE,
                    nickname TEXT NOT NULL DEFAULT '',
                    comment TEXT NOT NULL DEFAULT '',
                    ip_hash TEXT NOT NULL DEFAULT '',
                    static_count INTEGER NOT NULL DEFAULT 0,
                    animated_count INTEGER NOT NULL DEFAULT 0,
                    total_count INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS votes (
                    submission_id INTEGER NOT NULL,
                    emoji_id TEXT NOT NULL,
                    emoji_type TEXT NOT NULL,
                    PRIMARY KEY (submission_id, emoji_id),
                    FOREIGN KEY (submission_id) REFERENCES submissions(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_votes_emoji_id ON votes(emoji_id);
                CREATE INDEX IF NOT EXISTS idx_votes_type ON votes(emoji_type);

                CREATE TABLE IF NOT EXISTS custom_emojis (
                    id TEXT PRIMARY KEY,
                    slug TEXT NOT NULL UNIQUE,
                    display_name TEXT NOT NULL,
                    full_display_name TEXT NOT NULL,
                    character_name TEXT NOT NULL DEFAULT '공용',
                    source_label TEXT NOT NULL DEFAULT '커스텀 업로드',
                    tags TEXT NOT NULL DEFAULT '',
                    emoji_type TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    thumb_path TEXT NOT NULL DEFAULT '',
                    discord_path TEXT NOT NULL DEFAULT '',
                    file_size INTEGER NOT NULL DEFAULT 0,
                    dimensions TEXT NOT NULL DEFAULT '128x128',
                    sha256 TEXT NOT NULL,
                    visual_hash TEXT NOT NULL DEFAULT '',
                    uploader_nickname TEXT NOT NULL DEFAULT '',
                    uploader_token TEXT NOT NULL DEFAULT '',
                    ip_hash TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    sort_rank REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_custom_emojis_sha256 ON custom_emojis(sha256);
                CREATE INDEX IF NOT EXISTS idx_custom_emojis_vhash ON custom_emojis(visual_hash);
                """
            )
            # Safe idempotent migration for DBs created before tags/file_size/dimensions columns
            existing_cols = {
                r["name"] for r in conn.execute("PRAGMA table_info(custom_emojis)").fetchall()
            }
            if "tags" not in existing_cols:
                conn.execute("ALTER TABLE custom_emojis ADD COLUMN tags TEXT NOT NULL DEFAULT ''")
            if "file_size" not in existing_cols:
                conn.execute("ALTER TABLE custom_emojis ADD COLUMN file_size INTEGER NOT NULL DEFAULT 0")
            if "dimensions" not in existing_cols:
                conn.execute("ALTER TABLE custom_emojis ADD COLUMN dimensions TEXT NOT NULL DEFAULT '128x128'")

    @staticmethod
    def _custom_row_to_item(row: sqlite3.Row) -> dict[str, Any]:
        keys = row.keys()
        tags_csv = row["tags"] if "tags" in keys else ""
        tags = [t.strip() for t in str(tags_csv or "").split(",") if t.strip()]
        file_size = int(row["file_size"] or 0) if "file_size" in keys else 0
        dimensions = (row["dimensions"] or "128x128") if "dimensions" in keys else "128x128"
        return {
            "id": row["id"],
            "n": row["full_display_name"],
            "dn": row["full_display_name"],
            "ch": row["character_name"],
            "src": row["source_label"],
            "tags": tags,
            "slug": row["slug"],
            "t": row["emoji_type"],
            "g": "Custom",
            "c": "CustomUpload",
            "ck": "커스텀 업로드 (Custom)",
            "m": "custom",
            "r": float(row["sort_rank"]),
            "p": row["file_path"],
            "th": row["thumb_path"],
            "discord_p": row["discord_path"],
            "file_size": file_size,
            "dimensions": dimensions,
            "custom": True,
            "uploader": row["uploader_nickname"],
            "created_at": row["created_at"],
        }

    def refresh_custom_emojis_meta(self) -> None:
        """Reload custom_emojis from SQLite into in-memory emoji_meta (keeps remote-synced DBs fresh)."""
        with self._lock, self._connect() as conn:
            try:
                rows = conn.execute("SELECT * FROM custom_emojis ORDER BY sort_rank DESC").fetchall()
            except sqlite3.OperationalError:
                return
            live_custom: dict[str, dict[str, Any]] = {}
            for r in rows:
                item = self._custom_row_to_item(r)
                live_custom[item["id"]] = item
            stale = [
                eid
                for eid, meta in self.emoji_meta.items()
                if meta.get("custom") and eid not in live_custom
            ]
            for eid in stale:
                self.emoji_meta.pop(eid, None)
            self.emoji_meta.update(live_custom)

    def _load_custom_emojis_into_meta(self) -> None:
        self.refresh_custom_emojis_meta()

    def get_custom_items(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM custom_emojis ORDER BY sort_rank DESC").fetchall()
            return [self._custom_row_to_item(r) for r in rows]

    def list_custom_emojis_with_votes(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT c.*, COUNT(v.submission_id) AS votes
                FROM custom_emojis c
                LEFT JOIN votes v ON v.emoji_id = c.id
                GROUP BY c.id
                ORDER BY c.sort_rank DESC
                """
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                item = self._custom_row_to_item(r)
                item["votes"] = int(r["votes"] or 0)
                out.append(item)
            return out

    def get_all_slugs(self) -> set[str]:
        with self._lock:
            return {
                str(meta.get("slug")).lower()
                for meta in self.emoji_meta.values()
                if meta.get("slug")
            }

    def check_duplicate_image(
        self, raw_sha256: str, visual_hash: str, check_raw: bool = True
    ) -> Optional[dict[str, Any]]:
        """Check if an image matches any built-in catalog asset or previously uploaded custom emoji."""
        with self._lock:
            hit_id = (self.builtin_hashes.get(raw_sha256) if check_raw and raw_sha256 else None) or (
                self.builtin_hashes.get(visual_hash) if visual_hash else None
            )
            if hit_id and hit_id in self.emoji_meta:
                return self.emoji_meta[hit_id]
        with self._connect() as conn:
            if check_raw and raw_sha256:
                row = conn.execute(
                    "SELECT * FROM custom_emojis WHERE sha256 = ? OR (visual_hash != '' AND visual_hash = ?) LIMIT 1",
                    (raw_sha256, visual_hash),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM custom_emojis WHERE visual_hash != '' AND visual_hash = ? LIMIT 1",
                    (visual_hash,),
                ).fetchone()
            if row is not None:
                return self._custom_row_to_item(row)
        return None

    def add_custom_emoji(
        self,
        *,
        slug: str,
        display_name: str,
        full_display_name: str,
        character_name: str,
        source_label: str,
        tags_csv: str,
        emoji_type: str,
        file_path: str,
        thumb_path: str,
        discord_path: str,
        file_size: int,
        dimensions: str,
        sha256: str,
        visual_hash: str,
        uploader_nickname: str,
        uploader_token: str,
        ip_hash: str,
    ) -> dict[str, Any]:
        id_tail = slug[7:] if slug.startswith("custom_") else slug
        emoji_id = f"Custom_{id_tail}"
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        # High sort_rank so newest custom uploads appear at the top in "newest" sort
        sort_rank = 100000.0 + time.time() / 1000.0
        with self._lock, self._connect() as conn:
            if emoji_id in self.emoji_meta:
                raise ValueError(f"이미 존재하는 코드명입니다: :{slug}:")
            conn.execute(
                """
                INSERT INTO custom_emojis (
                    id, slug, display_name, full_display_name, character_name, source_label, tags,
                    emoji_type, file_path, thumb_path, discord_path, file_size, dimensions,
                    sha256, visual_hash, uploader_nickname, uploader_token, ip_hash, created_at, sort_rank
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    emoji_id,
                    slug,
                    display_name,
                    full_display_name,
                    character_name,
                    source_label,
                    tags_csv,
                    emoji_type,
                    file_path,
                    thumb_path,
                    discord_path,
                    file_size,
                    dimensions,
                    sha256,
                    visual_hash,
                    uploader_nickname,
                    uploader_token,
                    ip_hash,
                    now,
                    sort_rank,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM custom_emojis WHERE id = ?", (emoji_id,)).fetchone()
            item = self._custom_row_to_item(row)
            self.emoji_meta[emoji_id] = item
            return item

    def delete_custom_emoji(self, emoji_id: str, survey_dir: Path) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM custom_emojis WHERE id = ?", (emoji_id,)).fetchone()
            if row is None:
                return False

            affected_subs = [
                int(r["submission_id"])
                for r in conn.execute(
                    "SELECT DISTINCT submission_id FROM votes WHERE emoji_id = ?", (emoji_id,)
                ).fetchall()
            ]
            conn.execute("DELETE FROM votes WHERE emoji_id = ?", (emoji_id,))
            conn.execute("DELETE FROM custom_emojis WHERE id = ?", (emoji_id,))

            for sid in affected_subs:
                c = conn.execute(
                    """
                    SELECT COUNT(*) AS tot,
                           COALESCE(SUM(CASE WHEN emoji_type = 's' THEN 1 ELSE 0 END), 0) AS sc,
                           COALESCE(SUM(CASE WHEN emoji_type = 'a' THEN 1 ELSE 0 END), 0) AS ac
                    FROM votes WHERE submission_id = ?
                    """,
                    (sid,),
                ).fetchone()
                conn.execute(
                    "UPDATE submissions SET static_count = ?, animated_count = ?, total_count = ? WHERE id = ?",
                    (int(c["sc"]), int(c["ac"]), int(c["tot"]), sid),
                )

            conn.commit()
            self.emoji_meta.pop(emoji_id, None)

        # Clean up stored asset files outside DB lock
        custom_root = (survey_dir / "assets" / "custom").resolve()
        for col in ("file_path", "thumb_path", "discord_path"):
            rel = row[col]
            if not rel:
                continue
            fp = (survey_dir / rel).resolve()
            if str(fp).startswith(str(custom_root)) and fp.exists() and fp.is_file():
                try:
                    fp.unlink()
                except OSError:
                    pass
        return True

    def upsert_submission(
        self,
        voter_token: str,
        nickname: str,
        comment: str,
        emoji_ids: list[str],
        ip_hash: str,
    ) -> tuple[int, bool]:
        """Insert or update a voter's submission. Returns (submission_id, was_updated)."""
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        clean_ids: list[str] = []
        seen: set[str] = set()
        for eid in emoji_ids:
            if eid in self.emoji_meta and eid not in seen:
                seen.add(eid)
                clean_ids.append(eid)

        if not clean_ids:
            raise ValueError("유효한 이모티콘을 1개 이상 선택해주세요.")

        static_cnt = sum(1 for eid in clean_ids if self.emoji_meta[eid].get("t") != "a")
        anim_cnt = len(clean_ids) - static_cnt

        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM submissions WHERE voter_token = ?", (voter_token,)
            ).fetchone()

            if existing is not None:
                sub_id = int(existing["id"])
                was_updated = True
                conn.execute(
                    """
                    UPDATE submissions
                    SET updated_at = ?, nickname = ?, comment = ?, ip_hash = ?,
                        static_count = ?, animated_count = ?, total_count = ?
                    WHERE id = ?
                    """,
                    (now, nickname, comment, ip_hash, static_cnt, anim_cnt, len(clean_ids), sub_id),
                )
                conn.execute("DELETE FROM votes WHERE submission_id = ?", (sub_id,))
            else:
                was_updated = False
                cur = conn.execute(
                    """
                    INSERT INTO submissions
                        (submitted_at, updated_at, voter_token, nickname, comment, ip_hash,
                         static_count, animated_count, total_count)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (now, now, voter_token, nickname, comment, ip_hash, static_cnt, anim_cnt, len(clean_ids)),
                )
                sub_id = int(cur.lastrowid)

            conn.executemany(
                "INSERT INTO votes (submission_id, emoji_id, emoji_type) VALUES (?, ?, ?)",
                [
                    (sub_id, eid, "a" if self.emoji_meta[eid].get("t") == "a" else "s")
                    for eid in clean_ids
                ],
            )
            conn.commit()
            return (sub_id, was_updated)

    def get_my_vote(self, voter_token: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, submitted_at, updated_at, nickname, comment FROM submissions WHERE voter_token = ?",
                (voter_token,),
            ).fetchone()
            if row is None:
                return None
            vrows = conn.execute(
                "SELECT emoji_id FROM votes WHERE submission_id = ? ORDER BY rowid ASC",
                (row["id"],),
            ).fetchall()
            return {
                "found": True,
                "id": row["id"],
                "submitted_at": row["submitted_at"],
                "updated_at": row["updated_at"],
                "nickname": row["nickname"],
                "comment": row["comment"],
                "emoji_ids": [r["emoji_id"] for r in vrows],
            }

    def get_public_stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            s_row = conn.execute(
                "SELECT COUNT(*) AS cnt, MAX(updated_at) AS last_at FROM submissions"
            ).fetchone()
            v_row = conn.execute(
                """
                SELECT COUNT(*) AS total,
                       SUM(CASE WHEN emoji_type = 's' THEN 1 ELSE 0 END) AS s_cnt,
                       SUM(CASE WHEN emoji_type = 'a' THEN 1 ELSE 0 END) AS a_cnt,
                       COUNT(DISTINCT emoji_id) AS uniq
                FROM votes
                """
            ).fetchone()
            c_row = conn.execute("SELECT COUNT(*) AS cnt FROM custom_emojis").fetchone()
            return {
                "total_submissions": int(s_row["cnt"] or 0),
                "last_submitted_at": s_row["last_at"],
                "total_votes": int(v_row["total"] or 0),
                "static_votes": int(v_row["s_cnt"] or 0),
                "animated_votes": int(v_row["a_cnt"] or 0),
                "unique_voted_emojis": int(v_row["uniq"] or 0),
                "catalog_total": len(self.emoji_meta),
                "custom_count": int(c_row["cnt"] or 0),
                "db_path": str(self.db_path),
            }

    def get_ranking(self, type_filter: str = "all") -> list[dict[str, Any]]:
        self.refresh_custom_emojis_meta()
        where = ""
        params: tuple[Any, ...] = ()
        if type_filter in ("s", "static"):
            where = "WHERE emoji_type = 's'"
        elif type_filter in ("a", "animated"):
            where = "WHERE emoji_type = 'a'"

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT emoji_id, emoji_type, COUNT(*) AS votes
                FROM votes
                {where}
                GROUP BY emoji_id, emoji_type
                ORDER BY votes DESC, emoji_id ASC
                """,
                params,
            ).fetchall()

        out: list[dict[str, Any]] = []
        for r in rows:
            eid = r["emoji_id"]
            meta = self.emoji_meta.get(eid, {})
            out.append(
                {
                    "id": eid,
                    "t": r["emoji_type"],
                    "votes": int(r["votes"]),
                    "c": meta.get("c", ""),
                    "ck": meta.get("ck", ""),
                    "ch": meta.get("ch", ""),
                    "src": meta.get("src", ""),
                    "dn": meta.get("dn", meta.get("n", eid)),
                    "slug": meta.get("slug", _discord_emoji_slug(eid, meta)),
                    "custom": bool(meta.get("custom", False)),
                    "g": meta.get("g", ""),
                    "p": meta.get("p", ""),
                    "th": meta.get("th", ""),
                }
            )
        return out

    def get_submissions(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, submitted_at, updated_at, nickname, comment,
                       static_count, animated_count, total_count
                FROM submissions
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                vrows = conn.execute(
                    "SELECT emoji_id FROM votes WHERE submission_id = ? ORDER BY rowid ASC",
                    (r["id"],),
                ).fetchall()
                out.append(
                    {
                        "id": int(r["id"]),
                        "submitted_at": r["submitted_at"],
                        "updated_at": r["updated_at"],
                        "nickname": r["nickname"],
                        "comment": r["comment"],
                        "static_count": int(r["static_count"]),
                        "animated_count": int(r["animated_count"]),
                        "total_count": int(r["total_count"]),
                        "emoji_ids": [v["emoji_id"] for v in vrows],
                    }
                )
            return out

    def delete_submission(self, submission_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM submissions WHERE id = ?", (submission_id,))
            conn.commit()
            return cur.rowcount > 0

    def export_sqlite_snapshot(self) -> bytes:
        """Create an atomic, WAL-safe single-file SQLite snapshot for LAN DB sync."""
        fd, tmp_path = tempfile.mkstemp(prefix="er-db-snap-", suffix=".db")
        os.close(fd)
        try:
            with self._lock, self._connect() as src:
                dst = sqlite3.connect(tmp_path)
                try:
                    src.backup(dst)
                finally:
                    dst.close()
            return Path(tmp_path).read_bytes()
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _is_private_or_loopback(ip_str: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str.strip("[]"))
        return addr.is_loopback or addr.is_private
    except ValueError:
        return False


class RateLimiter:
    """Simple per-IP sliding-window rate limiter."""

    def __init__(self, max_requests: int = 25, window_sec: float = 60.0) -> None:
        self.max_requests = max_requests
        self.window_sec = window_sec
        self._hits: dict[str, list[float]] = defaultdict(list)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.window_sec
        with self._lock:
            arr = [t for t in self._hits[key] if t > cutoff]
            if len(arr) >= self.max_requests:
                self._hits[key] = arr
                return False
            arr.append(now)
            self._hits[key] = arr
            return True


def _discord_emoji_slug(eid: str, meta: Optional[dict[str, Any]] = None) -> str:
    """Return a clean, validated <=32-char Discord emoji shortcode ([a-z0-9_])."""
    if meta and meta.get("slug"):
        cand = str(meta["slug"]).strip().lower()
        if SLUG_RE.match(cand):
            return cand
    s = re.sub(r"^Emotion_(?:Common|Rare|Legendary|Spine)_", "", eid, flags=re.I)
    s = re.sub(r"^Emotion_", "", s, flags=re.I)
    s = re.sub(r"[^a-zA-Z0-9_]", "_", s).strip("_").lower()
    s = re.sub(r"_+", "_", s)
    if len(s) < 2:
        s = f"er_{s}"
    if len(s) > 32:
        s = s[:32].rstrip("_")
    return s


def _compute_visual_fingerprint(im: Image.Image) -> str:
    """Compute a deterministic perceptual hash (16x16 bbox-cropped RGBA dHash) for duplicate image detection."""
    rgba = im.convert("RGBA")
    bbox = rgba.getbbox()
    if bbox:
        rgba = rgba.crop(bbox)
    sm = rgba.resize((17, 16), Image.Resampling.LANCZOS)
    arr = np.asarray(sm, dtype=np.float32)
    alpha = arr[:, :, 3:4] / 255.0
    rgb = arr[:, :, :3] * alpha + 128.0 * (1.0 - alpha)
    gray = rgb.mean(axis=2)
    bits = (gray[:, 1:] > gray[:, :-1]).flatten()
    alpha_bits = (arr[:, :16, 3] > 64).flatten()
    packed = np.packbits(np.concatenate([bits, alpha_bits])).tobytes()
    return "vh:" + hashlib.sha256(packed).hexdigest()[:32]


def _compress_png_for_discord(src_png: Path, max_bytes: int = 250 * 1024) -> bytes:
    """Ensure a static PNG fits strictly under Discord's 256 KB emoji limit."""
    raw = src_png.read_bytes()
    if len(raw) <= max_bytes:
        return raw
    with Image.open(src_png) as im:
        rgba = im.convert("RGBA")
        for size in (256, 192, 128, 96):
            cp = rgba.copy()
            cp.thumbnail((size, size), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            cp.save(out, format="PNG", optimize=True)
            data = out.getvalue()
            if len(data) <= max_bytes:
                return data
        # Fallback: quantized PNG at 128x128
        cp = rgba.copy()
        cp.thumbnail((128, 128), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        cp.quantize(colors=128).save(out, format="PNG", optimize=True)
        return out.getvalue()


def _apply_square_crop(
    frame: Image.Image,
    target_size: int = DISCORD_EMOJI_SIZE,
    crop: Optional[dict[str, Any]] = None,
) -> Image.Image:
    """Render an RGBA image into a target_size x target_size transparent square using normalized (zoom, offset_x, offset_y)."""
    import math

    rgba = frame.convert("RGBA")
    w, h = rgba.size
    if w <= 0 or h <= 0:
        return Image.new("RGBA", (target_size, target_size), (0, 0, 0, 0))

    zoom = 1.0
    offset_x = 0.0
    offset_y = 0.0
    if isinstance(crop, dict):
        try:
            zoom = max(0.25, min(20.0, float(crop.get("zoom", 1.0))))
        except (TypeError, ValueError):
            zoom = 1.0
        try:
            offset_x = max(-10.0, min(10.0, float(crop.get("offset_x", 0.0))))
        except (TypeError, ValueError):
            offset_x = 0.0
        try:
            offset_y = max(-10.0, min(10.0, float(crop.get("offset_y", 0.0))))
        except (TypeError, ValueError):
            offset_y = 0.0

    scale = (zoom * target_size) / float(max(w, h))
    origin_x = (0.5 + offset_x) * target_size - (w * scale) / 2.0
    origin_y = (0.5 + offset_y) * target_size - (h * scale) / 2.0

    dx0 = max(0.0, origin_x)
    dy0 = max(0.0, origin_y)
    dx1 = min(float(target_size), origin_x + w * scale)
    dy1 = min(float(target_size), origin_y + h * scale)

    canvas = Image.new("RGBA", (target_size, target_size), (0, 0, 0, 0))
    if dx1 <= dx0 or dy1 <= dy0:
        return canvas

    # Crop only the visible source region first (prevents OOM on huge photos at high zoom)
    sx0 = max(0, min(w - 1, int(math.floor((dx0 - origin_x) / scale))))
    sy0 = max(0, min(h - 1, int(math.floor((dy0 - origin_y) / scale))))
    sx1 = max(sx0 + 1, min(w, int(math.ceil((dx1 - origin_x) / scale))))
    sy1 = max(sy0 + 1, min(h, int(math.ceil((dy1 - origin_y) / scale))))

    sub = rgba.crop((sx0, sy0, sx1, sy1))
    # Compute exact destination rect for the cropped integer source box
    sub_dx0 = origin_x + sx0 * scale
    sub_dy0 = origin_y + sy0 * scale
    sub_w = max(1, int(round((sx1 - sx0) * scale)))
    sub_h = max(1, int(round((sy1 - sy0) * scale)))

    resized = sub.resize((sub_w, sub_h), Image.Resampling.LANCZOS)
    canvas.paste(resized, (int(round(sub_dx0)), int(round(sub_dy0))), resized)
    return canvas


def _encode_discord_png(rgba: Image.Image, max_bytes: int = DISCORD_MAX_BYTES) -> tuple[bytes, int]:
    """Encode a square RGBA image into a Discord-compliant <=250KB PNG (128x128)."""
    sq = rgba.convert("RGBA")
    if sq.size != (DISCORD_EMOJI_SIZE, DISCORD_EMOJI_SIZE):
        sq = sq.resize((DISCORD_EMOJI_SIZE, DISCORD_EMOJI_SIZE), Image.Resampling.LANCZOS)

    out = io.BytesIO()
    sq.save(out, format="PNG", optimize=True, compress_level=9)
    data = out.getvalue()
    if len(data) <= max_bytes:
        return (data, DISCORD_EMOJI_SIZE)

    # Quantize while preserving alpha if raw RGBA PNG somehow exceeds 250KB
    for colors in (255, 192, 128, 96, 64):
        out = io.BytesIO()
        sq.quantize(colors=colors, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE).save(
            out, format="PNG", optimize=True, compress_level=9
        )
        data = out.getvalue()
        if len(data) <= max_bytes:
            return (data, DISCORD_EMOJI_SIZE)

    # Final fallback: 96x96
    sm = sq.resize((96, 96), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    sm.save(out, format="PNG", optimize=True, compress_level=9)
    return (out.getvalue(), 96)


def _measure_frames_union_bbox(
    rgba_frames: list[Image.Image],
    alpha_threshold: int = 96,
    tail_percentile: float = 0.008,
) -> tuple[Optional[tuple[int, int, int, int]], float, tuple[int, int]]:
    """Compute a robust occupancy-weighted bounding box across all RGBA frames.

    Accumulates how many frames each pixel is opaque (`alpha >= alpha_threshold`)
    and takes the `[tail_percentile, 1 - tail_percentile]` marginal mass range on
    X and Y. This prevents tiny flying sparkles/particles at the canvas edge from
    keeping the main character shrunken, while keeping >98% of the character's
    body and motion intact.

    Returns `(bbox_or_none, fill_ratio, (base_w, base_h))` where `bbox` is
    `(x0, y0, x1_exclusive, y1_exclusive)` and `fill_ratio` is `max(bw/w, bh/h)`.
    """
    if not rgba_frames:
        return (None, 1.0, (0, 0))
    base_w, base_h = rgba_frames[0].size
    if base_w <= 0 or base_h <= 0:
        return (None, 1.0, (base_w, base_h))

    heat = np.zeros((base_h, base_w), dtype=np.int32)
    for fr in rgba_frames:
        if fr.size != (base_w, base_h):
            fr = fr.resize((base_w, base_h), Image.Resampling.LANCZOS)
        alpha = np.asarray(fr, dtype=np.uint8)[:, :, 3]
        heat += (alpha >= alpha_threshold).astype(np.int32)

    total_mass = float(heat.sum())
    if total_mass <= 0.0:
        return (None, 1.0, (base_w, base_h))

    if tail_percentile > 0.0:
        col_cdf = np.cumsum(heat.sum(axis=0), dtype=np.float64) / total_mass
        row_cdf = np.cumsum(heat.sum(axis=1), dtype=np.float64) / total_mass
        x0 = int(np.searchsorted(col_cdf, tail_percentile))
        x1 = int(np.searchsorted(col_cdf, 1.0 - tail_percentile))
        y0 = int(np.searchsorted(row_cdf, tail_percentile))
        y1 = int(np.searchsorted(row_cdf, 1.0 - tail_percentile))
        x0 = max(0, min(base_w - 1, x0))
        x1 = max(x0, min(base_w - 1, x1))
        y0 = max(0, min(base_h - 1, y0))
        y1 = max(y0, min(base_h - 1, y1))
    else:
        ys, xs = np.where(heat >= 1)
        x0, x1 = int(xs.min()), int(xs.max())
        y0, y1 = int(ys.min()), int(ys.max())

    bw = x1 - x0 + 1
    bh = y1 - y0 + 1
    fill_ratio = max(bw / float(base_w), bh / float(base_h))
    return ((x0, y0, x1 + 1, y1 + 1), fill_ratio, (base_w, base_h))


def _trim_animated_frames_to_square(
    rgba_frames: list[Image.Image],
    *,
    pad_ratio: float = 0.04,
    alpha_threshold: int = 96,
    tail_percentile: float = 0.008,
    min_fill_trigger: float = 0.90,
) -> tuple[list[Image.Image], float, bool]:
    """Trim excess transparent margins & edge-sparkle padding across all animation frames.

    Uses the occupancy-weighted robust bounding box across all frames so moving
    body parts are preserved without jitter while stray edge particles do not
    shrink the character, then centers into a square canvas with `pad_ratio`
    breathing room so the character fills Discord's emoji slot cleanly.
    """
    bbox, fill_ratio, (base_w, base_h) = _measure_frames_union_bbox(
        rgba_frames,
        alpha_threshold=alpha_threshold,
        tail_percentile=tail_percentile,
    )
    if bbox is None or (fill_ratio >= min_fill_trigger and base_w == base_h):
        return (rgba_frames, fill_ratio, False)

    x0, y0, x1, y1 = bbox
    bw = x1 - x0
    bh = y1 - y0
    side = max(bw, bh)
    margin = max(2, int(round(side * pad_ratio)))

    # Expand crop window symmetrically around the core bbox within source bounds
    # so character outlines (outer 0.8% hair/edges) remain crisp instead of hard-cut.
    cx = (x0 + x1) / 2.0
    cy = (y0 + y1) / 2.0
    half_win = (side + margin * 2) / 2.0
    win_side = max(1, int(round(half_win * 2)))
    wx0 = int(round(cx - win_side / 2.0))
    wy0 = int(round(cy - win_side / 2.0))
    wx1 = wx0 + win_side
    wy1 = wy0 + win_side

    trimmed: list[Image.Image] = []
    for fr in rgba_frames:
        if fr.size != (base_w, base_h):
            fr = fr.resize((base_w, base_h), Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (win_side, win_side), (0, 0, 0, 0))
        sx0 = max(0, wx0)
        sy0 = max(0, wy0)
        sx1 = min(base_w, wx1)
        sy1 = min(base_h, wy1)
        if sx1 > sx0 and sy1 > sy0:
            patch = fr.crop((sx0, sy0, sx1, sy1))
            canvas.paste(patch, (sx0 - wx0, sy0 - wy0), patch)
        trimmed.append(canvas)

    return (trimmed, fill_ratio, True)


def _encode_discord_gif(
    rgba_frames: list[Image.Image],
    durations: list[int],
    max_bytes: int = DISCORD_MAX_BYTES,
    trim_transparent: bool = True,
) -> tuple[bytes, int]:
    """Encode RGBA frames into a Discord-compliant <=250KB animated GIF.

    Prioritizes full 128x128 resolution (exhausting frame-step and palette
    reductions before ever stepping down resolution) and optionally trims excess
    transparent margins using the union bounding box across all frames.
    """
    work_frames = rgba_frames
    if trim_transparent and work_frames:
        work_frames, _, _ = _trim_animated_frames_to_square(work_frames)

    presets = [
        (128, 1, 160),
        (128, 2, 128),
        (128, 2, 96),
        (128, 3, 96),
        (128, 3, 64),
        (128, 4, 64),
        (128, 5, 48),
        (112, 3, 64),
        (96, 3, 64),
        (96, 4, 48),
        (80, 4, 48),
        (64, 4, 32),
    ]
    best_data = b""
    best_size = DISCORD_EMOJI_SIZE
    n_total = len(work_frames)
    resized_cache: dict[tuple[int, int], tuple[np.ndarray, np.ndarray]] = {}

    for size, step, colors in presets:
        # Never collapse a multi-frame animation down to 1 static frame
        if n_total > 1 and step > 1 and n_total <= step:
            continue
        sel_frames: list[Image.Image] = []
        sel_durs: list[int] = []
        for idx in range(0, n_total, step):
            cache_key = (size, idx)
            cached = resized_cache.get(cache_key)
            if cached is None:
                fr = work_frames[idx]
                if fr.size != (size, size):
                    fr = fr.resize((size, size), Image.Resampling.LANCZOS)
                arr = np.asarray(fr, dtype=np.uint8)
                trans = arr[:, :, 3] < 96
                rgb = arr[:, :, :3].copy()
                if not bool(np.all(trans)):
                    rgb[trans] = np.median(rgb[~trans], axis=0).astype(np.uint8)
                cached = (rgb, trans)
                resized_cache[cache_key] = cached
            rgb, trans = cached
            if bool(np.all(trans)):
                pf = Image.new("P", (size, size), 255)
                pf.putpalette([0] * (256 * 3))
            else:
                q = Image.fromarray(rgb, "RGB").quantize(
                    colors=min(255, colors),
                    method=Image.Quantize.MEDIANCUT,
                    dither=Image.Dither.NONE,
                )
                q_arr = np.asarray(q, dtype=np.uint8).copy()
                q_arr[trans] = 255
                pal = q.getpalette() or [0] * (256 * 3)
                if len(pal) < 256 * 3:
                    pal = pal + [0] * (256 * 3 - len(pal))
                pal[255 * 3 : 255 * 3 + 3] = [0, 0, 0]
                pf = Image.fromarray(q_arr, "P")
                pf.putpalette(pal[: 256 * 3])
            pf.info["transparency"] = 255
            pf.info["disposal"] = 2
            sel_frames.append(pf)
            dur = sum(durations[idx : min(len(durations), idx + step)])
            sel_durs.append(max(20, int(round(dur / 10.0) * 10)))

        if not sel_frames:
            continue
        out = io.BytesIO()
        sel_frames[0].save(
            out,
            format="GIF",
            save_all=True,
            append_images=sel_frames[1:],
            duration=sel_durs,
            loop=0,
            disposal=2,
            transparency=255,
            optimize=False,
        )
        data = out.getvalue()
        best_data = data
        best_size = size
        if len(data) <= max_bytes:
            return (data, size)

    return (best_data, best_size)


def _is_default_crop(crop: Optional[dict[str, Any]]) -> bool:
    if not isinstance(crop, dict):
        return True
    try:
        z = float(crop.get("zoom", 1.0))
        ox = float(crop.get("offset_x", 0.0))
        oy = float(crop.get("offset_y", 0.0))
        return abs(z - 1.0) < 0.01 and abs(ox) < 0.01 and abs(oy) < 0.01
    except (TypeError, ValueError):
        return True


def _inspect_custom_image(
    raw_bytes: bytes,
    crop: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Validate uploaded image bytes, apply square frame crop, and prepare Discord-ready assets."""
    if not raw_bytes:
        raise ValueError("업로드할 이미지를 선택해주세요.")
    if len(raw_bytes) > MAX_CUSTOM_RAW_BYTES:
        raise ValueError("메모리 보호를 위해 50MB 이하의 이미지 파일만 처리할 수 있습니다.")

    raw_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    default_crop = _is_default_crop(crop)
    try:
        with Image.open(io.BytesIO(raw_bytes)) as im:
            fmt = (im.format or "").upper()
            if fmt not in ("PNG", "GIF", "WEBP", "JPEG", "MPO"):
                raise ValueError("PNG, GIF, WEBP, JPG 이미지 파일만 업로드할 수 있습니다.")
            w, h = im.size
            if w <= 0 or h <= 0 or (w * h) > MAX_CUSTOM_PIXELS:
                raise ValueError("이미지 해상도가 너무 커서 메모리 보호를 위해 처리할 수 없습니다.")

            n_frames = int(getattr(im, "n_frames", 1) or 1)
            is_anim = bool(getattr(im, "is_animated", False)) and n_frames > 1

            if is_anim:
                step = max(1, (n_frames + MAX_CUSTOM_FRAMES - 1) // MAX_CUSTOM_FRAMES)
                frames: list[Image.Image] = []
                durations: list[int] = []
                for idx in range(0, n_frames, step):
                    im.seek(idx)
                    cropped = _apply_square_crop(im, DISCORD_EMOJI_SIZE, crop)
                    frames.append(cropped)
                    dur = max(20, int(im.info.get("duration", 50) or 50))
                    durations.append(min(2000, dur * step))
                thumb_frame = frames[len(frames) // 2]
                vhash = _compute_visual_fingerprint(thumb_frame)
                return {
                    "emoji_type": "a",
                    "raw_sha256": raw_sha256,
                    "visual_hash": vhash,
                    "check_raw_hash": default_crop,
                    "frames": frames,
                    "durations": durations,
                    "thumb_frame": thumb_frame,
                }
            else:
                cropped = _apply_square_crop(im, DISCORD_EMOJI_SIZE, crop)
                vhash = _compute_visual_fingerprint(cropped)
                return {
                    "emoji_type": "s",
                    "raw_sha256": raw_sha256,
                    "visual_hash": vhash,
                    "check_raw_hash": default_crop,
                    "image": cropped,
                }
    except ValueError:
        raise
    except Exception:
        raise ValueError("유효한 이미지 파일이 아닙니다. PNG, GIF, WEBP, JPG 파일을 선택해주세요.")


def _write_custom_image_files(
    parsed: dict[str, Any], slug: str, survey_dir: Path
) -> tuple[str, str, str, int, str]:
    """Save Discord-ready (128x128, <=250KB) custom emoji assets under survey/assets/custom/.
    Returns (file_path, thumb_path, discord_path, file_size_bytes, dimensions).
    """
    custom_dir = survey_dir / "assets" / "custom"
    thumb_dir = custom_dir / "thumbs"
    custom_dir.mkdir(parents=True, exist_ok=True)
    thumb_dir.mkdir(parents=True, exist_ok=True)

    if parsed["emoji_type"] == "a":
        frames: list[Image.Image] = parsed["frames"]
        durations: list[int] = parsed["durations"]
        thumb_frame: Image.Image = parsed["thumb_frame"]

        gif_rel = f"assets/custom/{slug}.gif"
        thumb_rel = f"assets/custom/thumbs/{slug}.png"

        gif_bytes, final_dim = _encode_discord_gif(
            frames,
            durations,
            max_bytes=DISCORD_MAX_BYTES,
            trim_transparent=False,
        )
        (survey_dir / gif_rel).write_bytes(gif_bytes)
        thumb_frame.save(survey_dir / thumb_rel, format="PNG", optimize=True)
        return (gif_rel, thumb_rel, gif_rel, len(gif_bytes), f"{final_dim}x{final_dim}")
    else:
        png_rel = f"assets/custom/{slug}.png"
        png_bytes, final_dim = _encode_discord_png(parsed["image"], max_bytes=DISCORD_MAX_BYTES)
        (survey_dir / png_rel).write_bytes(png_bytes)
        return (png_rel, "", png_rel, len(png_bytes), f"{final_dim}x{final_dim}")


def _build_builtin_hash_index(survey_dir: Path, items: list[dict[str, Any]]) -> dict[str, str]:
    """Compute raw file SHA-256 index for built-in catalog assets for fast duplicate detection on upload."""
    hashes: dict[str, str] = {}
    for it in items:
        eid = it["id"]
        for key in ("p", "th"):
            rel = it.get(key)
            if not rel:
                continue
            fp = survey_dir / rel
            if fp.exists() and fp.is_file():
                try:
                    h = hashlib.sha256(fp.read_bytes()).hexdigest()
                    hashes.setdefault(h, eid)
                except OSError:
                    pass
    return hashes


def _compress_gif_for_discord(
    src_gif: Path,
    max_bytes: int = DISCORD_MAX_BYTES,
    trim_transparent: bool = True,
) -> bytes:
    """Compress & normalize an animated GIF to full 128x128 strictly under Discord's 256 KB limit."""
    raw = src_gif.read_bytes()
    rgba_frames: list[Image.Image] = []
    durations: list[int] = []
    with Image.open(src_gif) as im:
        w, h = im.size
        if not trim_transparent and len(raw) <= max_bytes and w == h >= DISCORD_EMOJI_SIZE:
            return raw
        n = int(getattr(im, "n_frames", 1) or 1)
        for i in range(n):
            im.seek(i)
            rgba_frames.append(im.convert("RGBA"))
            durations.append(max(20, int(im.info.get("duration", 40) or 40)))

    if len(raw) <= max_bytes and w == h >= DISCORD_EMOJI_SIZE:
        if not trim_transparent:
            return raw
        _, fill_ratio, _ = _measure_frames_union_bbox(rgba_frames)
        if fill_ratio >= 0.92:
            return raw

    gif_bytes, _ = _encode_discord_gif(
        rgba_frames,
        durations,
        max_bytes=max_bytes,
        trim_transparent=trim_transparent,
    )
    return gif_bytes or raw


COMPRESSIBLE_PREFIXES = (
    "application/json",
    "application/javascript",
    "text/",
)


class _StaticFileCache:
    """Thread-safe bounded LRU cache for static files (raw + pre-gzipped bytes + ETag)."""

    def __init__(self, max_bytes: int = 48 * 1024 * 1024) -> None:
        self.max_bytes = max_bytes
        self._total = 0
        self._lock = threading.Lock()
        # key -> (mtime_ns, size, etag, raw_bytes, gz_bytes_or_none)
        self._items: OrderedDict[str, tuple[int, int, str, bytes, Optional[bytes]]] = OrderedDict()

    def get(self, fpath: Path, ctype: str) -> Optional[tuple[str, bytes, Optional[bytes]]]:
        try:
            st = fpath.stat()
        except OSError:
            return None
        key = str(fpath)
        mtime_ns = st.st_mtime_ns
        size = st.st_size

        with self._lock:
            entry = self._items.get(key)
            if entry is not None and entry[0] == mtime_ns and entry[1] == size:
                self._items.move_to_end(key)
                return (entry[2], entry[3], entry[4])

        try:
            raw = fpath.read_bytes()
        except OSError:
            return None

        etag = f'"{mtime_ns:x}-{size:x}"'
        gz: Optional[bytes] = None
        if len(raw) >= 512 and ctype.startswith(COMPRESSIBLE_PREFIXES):
            gz = gzip.compress(raw, compresslevel=6)

        entry_bytes = len(raw) + (len(gz) if gz else 0)
        if entry_bytes <= self.max_bytes // 4:
            with self._lock:
                old = self._items.pop(key, None)
                if old is not None:
                    self._total -= len(old[3]) + (len(old[4]) if old[4] else 0)
                while self._items and self._total + entry_bytes > self.max_bytes:
                    _, evicted = self._items.popitem(last=False)
                    self._total -= len(evicted[3]) + (len(evicted[4]) if evicted[4] else 0)
                self._items[key] = (mtime_ns, size, etag, raw, gz)
                self._total += entry_bytes

        return (etag, raw, gz)


def create_server(
    host: str,
    port: int,
    survey_dir: Path,
    output_dir: Path,
    db_path: Path,
    allow_lan_admin: bool = True,
    public_url_provider: Optional[Callable[[], Optional[str]]] = None,
    sync_status_provider: Optional[Callable[[], dict[str, Any]]] = None,
    sync_now_hook: Optional[Callable[[], dict[str, Any]]] = None,
    remote_delete_hook: Optional[Callable[[int], bool]] = None,
    remote_delete_custom_hook: Optional[Callable[[str], bool]] = None,
    missing_asset_hook: Optional[Callable[[str], bool]] = None,
) -> ThreadingHTTPServer:
    emojis_json_path = survey_dir / "data" / "emojis.json"
    if not emojis_json_path.exists():
        raise FileNotFoundError(
            f"{emojis_json_path} not found. Run build_survey.bat first."
        )

    # Auto-build WebP thumbnail sprite sheets if missing (e.g. right after git pull on Laptop)
    try:
        from .build_survey import ensure_sprite_sheets

        ensure_sprite_sheets(survey_dir)
    except Exception as e:
        print(f"[survey] 스프라이트 시트 확인 건너뜀: {e}")

    raw_catalog = json.loads(emojis_json_path.read_text(encoding="utf-8"))
    base_items: list[dict[str, Any]] = list(raw_catalog.get("items", []))
    base_categories: list[dict[str, Any]] = list(raw_catalog.get("categories", []))
    static_cache = _StaticFileCache(max_bytes=48 * 1024 * 1024)
    character_catalog: list[tuple[str, str]] = [
        (c["key"], extract_ko_name(c.get("label", ""), c["key"]))
        for c in base_categories
        if c.get("group") == "character"
    ]
    emoji_meta = {it["id"]: it for it in base_items}
    builtin_hashes = _build_builtin_hash_index(survey_dir, base_items)
    db = SurveyDB(db_path=db_path, emoji_meta=emoji_meta, builtin_hashes=builtin_hashes)
    limiter = RateLimiter(max_requests=25, window_sec=60.0)
    upload_limiter = RateLimiter(max_requests=15, window_sec=600.0)
    ip_salt = hashlib.sha256(str(db_path.resolve()).encode("utf-8")).hexdigest()[:16]

    class SurveyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            # Suppress noisy asset logs; log API & errors cleanly
            if args and isinstance(args[0], str) and (
                "/api/" in args[0] or args[0].startswith("POST") or args[0].startswith("DELETE")
            ):
                print(f"[http] {self.address_string()} {format % args}")

        def _client_ip_raw(self) -> str:
            cf_ip = self.headers.get("Cf-Connecting-Ip")
            if cf_ip:
                return cf_ip.strip()
            xff = self.headers.get("X-Forwarded-For")
            if xff:
                return xff.split(",")[0].strip()
            return self.client_address[0]

        def _client_ip_hash(self) -> str:
            raw = f"{ip_salt}:{self._client_ip_raw()}".encode("utf-8")
            return hashlib.sha256(raw).hexdigest()[:16]

        def _is_local_admin(self) -> bool:
            """Allow /admin ONLY from localhost or direct local LAN (strictly blocks Cloudflare Tunnel/proxies)."""
            for proxy_hdr in (
                "Cf-Connecting-Ip",
                "Cf-Ray",
                "X-Forwarded-For",
                "X-Forwarded-Host",
                "Forwarded",
            ):
                if self.headers.get(proxy_hdr):
                    return False

            peer_ip = self.client_address[0]
            host_hdr = (self.headers.get("Host") or "").split(":")[0].lower().strip()

            if peer_ip in ("127.0.0.1", "::1"):
                return host_hdr in ("127.0.0.1", "localhost", "[::1]") or _is_private_or_loopback(host_hdr)

            if allow_lan_admin and _is_private_or_loopback(peer_ip):
                # Reject public hostnames (e.g. *.trycloudflare.com)
                return host_hdr == "localhost" or _is_private_or_loopback(host_hdr)

            return False

        def _accepts_gzip(self) -> bool:
            return "gzip" in (self.headers.get("Accept-Encoding") or "").lower()

        def _send_bytes(
            self,
            status: int,
            body: bytes,
            content_type: str,
            extra_headers: Optional[dict[str, str]] = None,
            precompressed_gz: Optional[bytes] = None,
        ) -> None:
            try:
                payload = body
                use_gz = False
                if status == HTTPStatus.OK and self._accepts_gzip():
                    if precompressed_gz is not None:
                        payload = precompressed_gz
                        use_gz = True
                    elif len(body) >= 512 and content_type.startswith(COMPRESSIBLE_PREFIXES):
                        payload = gzip.compress(body, compresslevel=6)
                        use_gz = True

                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(payload)))
                if use_gz:
                    self.send_header("Content-Encoding", "gzip")
                    self.send_header("Vary", "Accept-Encoding")
                if extra_headers:
                    for k, v in extra_headers.items():
                        self.send_header(k, v)
                self.end_headers()
                if payload:
                    self.wfile.write(payload)
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, TimeoutError):
                # Harmless when visitor scrolls away / cancels in-flight image requests
                pass

        def _send_json(self, status: int, data: Any) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self._send_bytes(
                status,
                body,
                "application/json; charset=utf-8",
                {"Cache-Control": "no-store"},
            )

        def _require_admin(self) -> bool:
            if not self._is_local_admin():
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"ok": False, "error": "관리자 페이지는 서버가 실행 중인 PC(127.0.0.1)에서만 접속할 수 있습니다."},
                )
                return False
            return True

        def _serve_file(self, fpath: Path, cache_control: str = "no-cache") -> None:
            if not fpath.exists() or not fpath.is_file():
                self._send_bytes(HTTPStatus.NOT_FOUND, b"Not Found", "text/plain; charset=utf-8")
                return
            ext = fpath.suffix.lower()
            ctype = MIME_MAP.get(ext) or mimetypes.guess_type(str(fpath))[0] or "application/octet-stream"
            cached = static_cache.get(fpath, ctype)
            if cached is None:
                self._send_bytes(HTTPStatus.NOT_FOUND, b"Not Found", "text/plain; charset=utf-8")
                return
            etag, data, gz_data = cached
            inm = (self.headers.get("If-None-Match") or "").strip()
            if inm and (inm == etag or etag in [t.strip() for t in inm.split(",")]):
                try:
                    self.send_response(HTTPStatus.NOT_MODIFIED)
                    self.send_header("ETag", etag)
                    self.send_header("Cache-Control", cache_control)
                    self.end_headers()
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, TimeoutError):
                    pass
                return
            self._send_bytes(
                HTTPStatus.OK,
                data,
                ctype,
                {"Cache-Control": cache_control, "ETag": etag},
                precompressed_gz=gz_data,
            )

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(parsed.path)
            qs = urllib.parse.parse_qs(parsed.query)

            # Public API
            if path == "/api/catalog":
                custom_items = db.get_custom_items()
                merged_items = custom_items + base_items
                cats = [dict(c) for c in base_categories]
                if custom_items:
                    cats.insert(
                        0,
                        {
                            "key": "CustomUpload",
                            "label": "커스텀 업로드 (Custom)",
                            "group": "other",
                            "count": len(custom_items),
                        },
                    )
                return self._send_json(
                    HTTPStatus.OK,
                    {
                        "client": raw_catalog.get("client", {}),
                        "generated_at": raw_catalog.get("generated_at", ""),
                        "naming_schema_version": raw_catalog.get("naming_schema_version", 2),
                        "sprites": raw_catalog.get("sprites"),
                        "custom_count": len(custom_items),
                        "categories": cats,
                        "items": merged_items,
                    },
                )

            if path == "/api/stats":
                st = db.get_public_stats()
                return self._send_json(
                    HTTPStatus.OK,
                    {
                        "total_submissions": st["total_submissions"],
                        "total_votes": st["total_votes"],
                        "custom_count": st["custom_count"],
                    },
                )

            if path == "/api/my-vote":
                tok = (qs.get("voter_token") or [""])[0].strip()
                if not tok or len(tok) < 8:
                    return self._send_json(HTTPStatus.OK, {"found": False})
                res = db.get_my_vote(tok)
                return self._send_json(HTTPStatus.OK, res or {"found": False})

            # Local-only Admin UI & APIs
            if path in ("/admin", "/admin/", "/admin.html"):
                if not self._require_admin():
                    return
                return self._serve_file(survey_dir / "admin.html", cache_control="no-store")

            if path == "/api/admin/overview":
                if not self._require_admin():
                    return
                db.refresh_custom_emojis_meta()
                stats = db.get_public_stats()
                ranking = db.get_ranking("all")
                submissions = db.get_submissions(limit=200)
                custom_emojis = db.list_custom_emojis_with_votes()
                # Send lightweight meta map only for emojis appearing in submissions
                sub_eids = {eid for s in submissions for eid in s["emoji_ids"]}
                slim_meta = {
                    eid: {
                        "p": emoji_meta[eid].get("p", ""),
                        "th": emoji_meta[eid].get("th", ""),
                        "dn": emoji_meta[eid].get("dn", emoji_meta[eid].get("n", eid)),
                        "slug": emoji_meta[eid].get("slug", ""),
                        "src": emoji_meta[eid].get("src", ""),
                    }
                    for eid in sub_eids
                    if eid in emoji_meta
                }
                return self._send_json(
                    HTTPStatus.OK,
                    {
                        "stats": stats,
                        "ranking": ranking,
                        "submissions": submissions,
                        "custom_emojis": custom_emojis,
                        "emoji_meta": slim_meta,
                        "public_url": public_url_provider() if public_url_provider else None,
                        "sync": sync_status_provider() if sync_status_provider else None,
                    },
                )

            if path == "/api/admin/info":
                if not self._require_admin():
                    return
                return self._send_json(
                    HTTPStatus.OK,
                    {
                        "public_url": public_url_provider() if public_url_provider else None,
                        "server_time": time.strftime("%Y-%m-%d %H:%M:%S"),
                    },
                )

            if path == "/api/admin/export/db":
                if not self._require_admin():
                    return
                snap = db.export_sqlite_snapshot()
                return self._send_bytes(
                    HTTPStatus.OK,
                    snap,
                    "application/x-sqlite3",
                    {
                        "Content-Disposition": 'attachment; filename="survey.db"',
                        "Cache-Control": "no-store",
                    },
                )

            if path == "/api/admin/export/ranking.csv":
                if not self._require_admin():
                    return
                stats = db.get_public_stats()
                total_subs = max(1, stats["total_submissions"])
                ranking = db.get_ranking("all")
                buf = io.StringIO()
                writer = csv.writer(buf)
                writer.writerow(
                    ["순위", "구분", "표시명", "캐릭터/대상", "입수 경로", "디스코드 코드", "원본 ID", "등급", "득표수", "응답자 대비 비율(%)"]
                )
                for idx, r in enumerate(ranking, 1):
                    pct = round(r["votes"] / total_subs * 100, 1)
                    writer.writerow(
                        [
                            idx,
                            "동적 GIF" if r["t"] == "a" else "정적 PNG",
                            r.get("dn") or r["id"],
                            r.get("ch") or r["ck"] or r["c"],
                            r.get("src") or r["ck"] or r["c"],
                            r.get("slug") or _discord_emoji_slug(r["id"]),
                            r["id"],
                            r["g"],
                            r["votes"],
                            pct,
                        ]
                    )
                csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
                return self._send_bytes(
                    HTTPStatus.OK,
                    csv_bytes,
                    "text/csv; charset=utf-8",
                    {
                        "Content-Disposition": 'attachment; filename="emoji_ranking.csv"',
                        "Cache-Control": "no-store",
                    },
                )

            if path == "/api/admin/export/submissions.csv":
                if not self._require_admin():
                    return
                subs = db.get_submissions(limit=100000)
                buf = io.StringIO()
                writer = csv.writer(buf)
                writer.writerow(["ID", "최초 제출", "최종 수정", "닉네임", "총 선택", "정적 수", "동적 수", "선택 이모티콘 ID", "추가 의견"])
                for s in subs:
                    writer.writerow(
                        [
                            s["id"],
                            s["submitted_at"],
                            s["updated_at"],
                            s["nickname"],
                            s["total_count"],
                            s["static_count"],
                            s["animated_count"],
                            ", ".join(s["emoji_ids"]),
                            s["comment"],
                        ]
                    )
                csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
                return self._send_bytes(
                    HTTPStatus.OK,
                    csv_bytes,
                    "text/csv; charset=utf-8",
                    {
                        "Content-Disposition": 'attachment; filename="emoji_submissions.csv"',
                        "Cache-Control": "no-store",
                    },
                )

            if path == "/api/admin/export/backup.json":
                if not self._require_admin():
                    return
                payload = {
                    "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "stats": db.get_public_stats(),
                    "ranking": db.get_ranking("all"),
                    "submissions": db.get_submissions(limit=100000),
                }
                raw = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
                return self._send_bytes(
                    HTTPStatus.OK,
                    raw,
                    "application/json; charset=utf-8",
                    {
                        "Content-Disposition": 'attachment; filename="emoji_survey_backup.json"',
                        "Cache-Control": "no-store",
                    },
                )

            if path == "/api/admin/export/top.zip":
                if not self._require_admin():
                    return
                try:
                    limit = max(1, min(500, int((qs.get("limit") or ["100"])[0])))
                except ValueError:
                    limit = 100
                tf = (qs.get("type") or ["all"])[0]
                discord_mode = (qs.get("discord") or ["0"])[0] in ("1", "true", "yes")

                if tf == "discord_100_100":
                    ranking = db.get_ranking("s")[:100] + db.get_ranking("a")[:100]
                    discord_mode = True
                else:
                    ranking = db.get_ranking(tf)[:limit]

                zbuf = io.BytesIO()
                with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    csv_buf = io.StringIO()
                    w = csv.writer(csv_buf)
                    w.writerow(
                        ["순위", "구분", "표시명", "캐릭터/대상", "입수 경로", "디스코드 코드", "원본 ID", "득표수", "파일크기(KB)", "파일경로"]
                    )
                    s_rank = 0
                    a_rank = 0
                    used_zip_names: set[str] = set()
                    for idx, r in enumerate(ranking, 1):
                        eid = r["id"]
                        meta = emoji_meta.get(eid, {})
                        is_anim = r["t"] == "a"
                        base_slug = _discord_emoji_slug(eid, meta)
                        slug = base_slug if discord_mode else f"{idx:03d}_{r['votes']}votes_{base_slug}"
                        if slug in used_zip_names:
                            n_suf = 2
                            while f"{slug[:29]}_{n_suf}" in used_zip_names:
                                n_suf += 1
                            slug = f"{slug[:29]}_{n_suf}"
                        used_zip_names.add(slug)

                        if is_anim:
                            a_rank += 1
                            if meta.get("custom") and meta.get("discord_p"):
                                src = survey_dir / meta["discord_p"]
                            else:
                                src = output_dir / "animated" / "gif" / f"{eid}.gif"
                            if src.exists():
                                arc = f"animated/{slug}.gif"
                                fbytes = _compress_gif_for_discord(src) if discord_mode else src.read_bytes()
                            else:
                                # Fallback on laptop package where raw output/ is omitted
                                alt_webp = survey_dir / (meta.get("p") or f"assets/animated/{eid}.webp")
                                if not alt_webp.exists():
                                    continue
                                arc = f"animated/{slug}.webp"
                                fbytes = alt_webp.read_bytes()
                        else:
                            s_rank += 1
                            if meta.get("custom") and meta.get("p"):
                                src = survey_dir / meta["p"]
                            else:
                                src = output_dir / "static" / f"{eid}.png"
                                if not src.exists():
                                    src = survey_dir / "assets" / "static" / f"{eid}.png"
                            if not src.exists():
                                continue
                            arc = f"static/{slug}.png"
                            fbytes = _compress_png_for_discord(src) if discord_mode else src.read_bytes()

                        zf.writestr(arc, fbytes)
                        rank_num = (a_rank if is_anim else s_rank) if tf == "discord_100_100" else idx
                        w.writerow(
                            [
                                rank_num,
                                "동적 GIF" if is_anim else "정적 PNG",
                                r.get("dn") or eid,
                                r.get("ch") or r["ck"],
                                r.get("src") or r["ck"],
                                base_slug,
                                eid,
                                r["votes"],
                                round(len(fbytes) / 1024, 1),
                                arc,
                            ]
                        )
                    zf.writestr("ranking.csv", ("\ufeff" + csv_buf.getvalue()).encode("utf-8"))

                fname = (
                    "discord_top_100s_100a_emojis.zip"
                    if tf == "discord_100_100"
                    else f"top_{len(ranking)}_{tf}{'_discord' if discord_mode else ''}_emojis.zip"
                )
                return self._send_bytes(
                    HTTPStatus.OK,
                    zbuf.getvalue(),
                    "application/zip",
                    {
                        "Content-Disposition": f'attachment; filename="{fname}"',
                        "Cache-Control": "no-store",
                    },
                )

            # Static files from survey/
            rel = "index.html" if path in ("", "/") else path.lstrip("/")
            if rel.lower() in ("admin.html", "google_form_setup.gs"):
                self._send_bytes(HTTPStatus.FORBIDDEN, b"Forbidden", "text/plain; charset=utf-8")
                return

            resolved = (survey_dir / rel).resolve()
            if not str(resolved).startswith(str(survey_dir.resolve())):
                self._send_bytes(HTTPStatus.FORBIDDEN, b"Forbidden", "text/plain; charset=utf-8")
                return

            # Remote-admin mode: lazily pull missing image assets from the Laptop server and cache them
            if (
                missing_asset_hook is not None
                and rel.startswith("assets/")
                and not resolved.exists()
            ):
                try:
                    missing_asset_hook(rel)
                except Exception:
                    pass
            cache_hdr = (
                "public, max-age=60"
                if rel.startswith("assets/custom/")
                else ("public, max-age=31536000, immutable" if rel.startswith("assets/") else "no-cache")
            )
            self._serve_file(resolved, cache_control=cache_hdr)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/api/admin/sync-now":
                if not self._require_admin():
                    return
                if sync_now_hook is None:
                    return self._send_json(HTTPStatus.OK, {"ok": True, "mode": "local"})
                res = sync_now_hook()
                return self._send_json(HTTPStatus.OK, res)

            if parsed.path == "/api/custom-emoji":
                return self._handle_custom_emoji_upload()

            if parsed.path != "/api/submit":
                return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"})

            ip_h = self._client_ip_hash()
            if not limiter.allow(ip_h):
                return self._send_json(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    {"ok": False, "error": "요청이 너무 많습니다. 잠시 후 다시 시도해주세요."},
                )

            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if length <= 0 or length > 512 * 1024:
                return self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "잘못된 요청 크기입니다."})

            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                return self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "JSON 파싱 오류"})

            voter_token = str(body.get("voter_token") or "").strip()
            if not re.match(r"^[a-zA-Z0-9_-]{8,80}$", voter_token):
                return self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "유효하지 않은 voter_token"})

            nickname = str(body.get("nickname") or "").strip()[:60]
            comment = str(body.get("comment") or "").strip()[:500]
            emoji_ids = body.get("emoji_ids")
            if not isinstance(emoji_ids, list) or not emoji_ids:
                return self._send_json(
                    HTTPStatus.BAD_REQUEST, {"ok": False, "error": "이모티콘을 1개 이상 선택해주세요."}
                )

            try:
                sub_id, updated = db.upsert_submission(
                    voter_token=voter_token,
                    nickname=nickname,
                    comment=comment,
                    emoji_ids=[str(x) for x in emoji_ids],
                    ip_hash=ip_h,
                )
            except ValueError as e:
                return self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(e)})
            except Exception as e:
                return self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(e)})

            st = db.get_public_stats()
            action_str = "UPDATED" if updated else "NEW"
            print(
                f"[vote] {action_str} #{sub_id} nick={nickname!r} count={len(emoji_ids)} "
                f"(total_subs={st['total_submissions']})"
            )
            return self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "submission_id": sub_id,
                    "updated": updated,
                    "summary": {
                        "total_submissions": st["total_submissions"],
                        "total_votes": st["total_votes"],
                    },
                },
            )

        def _handle_custom_emoji_upload(self) -> None:
            ip_h = self._client_ip_hash()
            if not upload_limiter.allow(ip_h):
                return self._send_json(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    {"ok": False, "error": "커스텀 이모지 업로드 요청이 너무 많습니다. 잠시 후 다시 시도해주세요."},
                )

            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0

            ctype = (self.headers.get("Content-Type") or "").lower()
            is_binary = ctype.startswith("application/octet-stream") or ctype.startswith("image/")
            max_len = MAX_CUSTOM_RAW_BYTES if is_binary else MAX_CUSTOM_JSON_BYTES
            if length <= 0 or length > max_len:
                return self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "메모리 보호를 위해 50MB 이하의 이미지 파일만 처리할 수 있습니다."},
                )

            if is_binary:
                meta_hdr = (self.headers.get("X-Emoji-Meta") or "").strip()
                try:
                    meta = json.loads(base64.b64decode(meta_hdr).decode("utf-8")) if meta_hdr else {}
                except Exception:
                    return self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "메타데이터 헤더 파싱 오류"})
                raw_bytes = self.rfile.read(length)
            else:
                try:
                    meta = json.loads(self.rfile.read(length).decode("utf-8"))
                except Exception:
                    return self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "JSON 파싱 오류"})
                image_data = str(meta.get("image_data") or "").strip()
                if not image_data:
                    return self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "업로드할 이미지를 선택해주세요."})
                if "," in image_data and image_data.lower().startswith("data:"):
                    image_data = image_data.split(",", 1)[1]
                try:
                    raw_bytes = base64.b64decode(image_data, validate=True)
                except Exception:
                    return self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "이미지 인코딩 데이터가 올바르지 않습니다."})

            display_name = str(meta.get("display_name") or "")
            raw_slug = str(meta.get("slug") or "")
            character_name = str(meta.get("character_name") or "")
            tags_raw = str(meta.get("tags") or "")
            filename = str(meta.get("filename") or "")[:120]
            uploader_nickname = str(meta.get("uploader_nickname") or "").strip()[:60]
            voter_token = str(meta.get("voter_token") or "").strip()[:80]
            crop = meta.get("crop") if isinstance(meta.get("crop"), dict) else None

            try:
                fields = validate_custom_emoji_fields(
                    display_name=display_name,
                    raw_slug=raw_slug,
                    character_name=character_name,
                    existing_slugs=db.get_all_slugs(),
                    tags_raw=tags_raw,
                    filename=filename,
                    character_catalog=character_catalog,
                )
                parsed_img = _inspect_custom_image(raw_bytes, crop=crop)
            except ValueError as e:
                return self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(e)})

            dup = db.check_duplicate_image(
                parsed_img["raw_sha256"],
                parsed_img["visual_hash"],
                check_raw=bool(parsed_img.get("check_raw_hash", True)),
            )
            if dup is not None:
                dup_name = dup.get("dn") or dup.get("n") or dup.get("id")
                dup_slug = dup.get("slug") or dup.get("id")
                return self._send_json(
                    HTTPStatus.CONFLICT,
                    {
                        "ok": False,
                        "error": f"이미 등록된 동일한 이미지가 존재합니다: {dup_name} (:{dup_slug}:)",
                        "duplicate_id": dup.get("id"),
                    },
                )

            written_rels: list[str] = []
            try:
                file_rel, thumb_rel, discord_rel, file_size, dimensions = _write_custom_image_files(
                    parsed_img, fields["slug"], survey_dir
                )
                written_rels = [r for r in (file_rel, thumb_rel, discord_rel) if r]
                item = db.add_custom_emoji(
                    slug=fields["slug"],
                    display_name=fields["display_name"],
                    full_display_name=fields["full_display_name"],
                    character_name=fields["character_name"],
                    source_label=fields["source_label"],
                    tags_csv=fields["tags_csv"],
                    emoji_type=parsed_img["emoji_type"],
                    file_path=file_rel,
                    thumb_path=thumb_rel,
                    discord_path=discord_rel,
                    file_size=file_size,
                    dimensions=dimensions,
                    sha256=parsed_img["raw_sha256"],
                    visual_hash=parsed_img["visual_hash"],
                    uploader_nickname=uploader_nickname,
                    uploader_token=voter_token,
                    ip_hash=ip_h,
                )
            except (ValueError, sqlite3.IntegrityError) as e:
                for rel in written_rels:
                    try:
                        (survey_dir / rel).unlink(missing_ok=True)
                    except OSError:
                        pass
                return self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(e)})
            except Exception as e:
                for rel in written_rels:
                    try:
                        (survey_dir / rel).unlink(missing_ok=True)
                    except OSError:
                        pass
                return self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"업로드 처리 실패: {e}"})

            print(
                f"[custom] UPLOAD {item['id']} dn={item['dn']!r} type={item['t']} "
                f"{dimensions} {round(file_size/1024, 1)}KB tags={fields['tags']} uploader={uploader_nickname!r}"
            )
            return self._send_json(HTTPStatus.CREATED, {"ok": True, "item": item})

        def do_DELETE(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            m_custom = re.match(r"^/api/admin/custom-emoji/([A-Za-z0-9_.-]+)$", parsed.path)
            if m_custom:
                if not self._require_admin():
                    return
                emoji_id = urllib.parse.unquote(m_custom.group(1))
                if remote_delete_custom_hook is not None:
                    ok = remote_delete_custom_hook(emoji_id)
                else:
                    ok = db.delete_custom_emoji(emoji_id, survey_dir)
                print(f"[custom] DELETE {emoji_id} ok={ok}")
                return self._send_json(HTTPStatus.OK, {"ok": ok, "deleted_id": emoji_id})

            m = re.match(r"^/api/admin/submission/(\d+)$", parsed.path)
            if not m:
                return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"})
            if not self._require_admin():
                return
            sub_id = int(m.group(1))
            if remote_delete_hook is not None:
                ok = remote_delete_hook(sub_id)
            else:
                ok = db.delete_submission(sub_id)
            return self._send_json(HTTPStatus.OK, {"ok": ok, "deleted_id": sub_id})

    class QuietThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True

        def handle_error(self, request: Any, client_address: Any) -> None:
            import sys
            _, exc, _ = sys.exc_info()
            if isinstance(exc, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, TimeoutError)):
                return
            super().handle_error(request, client_address)

    server = QuietThreadingHTTPServer((host, port), SurveyHandler)
    server.daemon_threads = True
    return server


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run self-hosted Eternal Return emoji survey server.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8080, help="Bind port (default: 8080)")
    parser.add_argument("--survey-dir", default=str(DEFAULT_SURVEY_DIR), help="Survey static directory")
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR), help="High-res extractor output directory")
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH), help="SQLite database path")
    args = parser.parse_args(argv)

    srv = create_server(
        host=args.host,
        port=args.port,
        survey_dir=Path(args.survey_dir),
        output_dir=Path(args.output_dir),
        db_path=Path(args.db),
    )
    print(f"[server] Listening on http://{args.host}:{args.port}")
    print(f"[server] Admin dashboard (local PC only): http://{args.host}:{args.port}/admin")
    print(f"[server] SQLite DB: {Path(args.db).resolve()}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[server] Shutting down...")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
