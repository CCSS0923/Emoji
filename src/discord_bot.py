"""Discord Server Auto-Sync Emoji Bot powered by live Eternal Return Emoji Survey results.

Maintains up to N static + N animated server emojis (default: 100 static, 100 animated)
ranked highest-votes to lowest-votes among emojis with at least `min_votes` (default: 2).
Protects existing manually uploaded server emojis by tracking only bot-managed emojis
in `data/discord_bot_state.json`.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import dataclasses
import io
import json
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Optional

from PIL import Image

from .survey_server import (
    DEFAULT_DB_PATH,
    DEFAULT_OUTPUT_DIR,
    DEFAULT_SURVEY_DIR,
    DISCORD_EMOJI_SIZE,
    DISCORD_MAX_BYTES,
    PROJECT_ROOT,
    _compress_gif_for_discord,
    _compress_png_for_discord,
    _discord_emoji_slug,
    _encode_discord_gif,
    _encode_discord_png,
    _measure_frames_union_bbox,
)

DEFAULT_BOT_CONFIG_PATH = PROJECT_ROOT / "discord_bot.json"
DEFAULT_STATE_PATH = PROJECT_ROOT / "data" / "discord_bot_state.json"
DEFAULT_USAGE_DB_PATH = PROJECT_ROOT / "data" / "emoji_usage.db"
VALID_DISCORD_EMOJI_NAME_RE = re.compile(r"^[a-zA-Z0-9_]{2,32}$")
CUSTOM_EMOJI_TAG_RE = re.compile(r"<(a?):([a-zA-Z0-9_]{2,32}):(\d{15,22})>")
ANIMATED_OPTIMIZED_VERSION = 3
DISCORD_HOURLY_WINDOW_SEC = 3600.0


# ---------------------------------------------------------------------------
# Configuration & Managed State
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class BotConfig:
    bot_token: str = ""
    guild_id: int = 0
    log_channel_id: int = 0
    survey_server_url: str = "http://127.0.0.1:8080"
    db_path: str = "data/survey.db"
    min_votes: int = 2
    max_static: int = 100
    max_animated: int = 100
    sync_interval_sec: int = 60
    max_adds_per_sync: int = 20
    auto_sync_enabled: bool = True
    auto_refresh_animated: bool = True
    max_refreshes_per_sync: int = 5
    hourly_create_limit: int = 42
    dry_run: bool = False
    protected_names: list[str] = dataclasses.field(default_factory=list)
    managed_state_path: str = "data/discord_bot_state.json"
    usage_db_path: str = "data/emoji_usage.db"

    @classmethod
    def load(cls, path: Path) -> "BotConfig":
        raw: dict[str, Any] = {}
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
        cfg = cls(
            bot_token=str(os.environ.get("DISCORD_BOT_TOKEN") or raw.get("bot_token") or "").strip(),
            guild_id=int(os.environ.get("DISCORD_GUILD_ID") or raw.get("guild_id") or 0),
            log_channel_id=int(os.environ.get("DISCORD_LOG_CHANNEL_ID") or raw.get("log_channel_id") or 0),
            survey_server_url=str(raw.get("survey_server_url", "http://127.0.0.1:8080")).strip().rstrip("/"),
            db_path=str(raw.get("db_path", "data/survey.db")).strip(),
            min_votes=max(1, int(raw.get("min_votes", 2))),
            max_static=max(0, int(raw.get("max_static", 100))),
            max_animated=max(0, int(raw.get("max_animated", 100))),
            sync_interval_sec=max(15, int(raw.get("sync_interval_sec", 60))),
            max_adds_per_sync=max(1, int(raw.get("max_adds_per_sync", 20))),
            auto_sync_enabled=bool(raw.get("auto_sync_enabled", True)),
            auto_refresh_animated=bool(raw.get("auto_refresh_animated", True)),
            max_refreshes_per_sync=max(1, min(20, int(raw.get("max_refreshes_per_sync", 5)))),
            hourly_create_limit=max(5, min(48, int(raw.get("hourly_create_limit", 42)))),
            dry_run=bool(raw.get("dry_run", False)),
            protected_names=[str(x).strip() for x in (raw.get("protected_names") or []) if str(x).strip()],
            managed_state_path=str(raw.get("managed_state_path", "data/discord_bot_state.json")).strip(),
            usage_db_path=str(raw.get("usage_db_path", "data/emoji_usage.db")).strip(),
        )
        return cfg

    def save(self, path: Path) -> None:
        data = dataclasses.asdict(self)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(path)

    def resolve_path(self, rel_or_abs: str) -> Path:
        p = Path(rel_or_abs)
        return p if p.is_absolute() else (PROJECT_ROOT / p)


class ManagedStateStore:
    """Persists the set of Discord emoji IDs created/managed by this bot and manually deleted exclusions."""

    def __init__(self, state_path: Path) -> None:
        self.state_path = state_path
        self.managed: dict[str, dict[str, Any]] = {}
        self.manually_deleted: dict[str, dict[str, Any]] = {}
        self.recent_create_timestamps: list[float] = []
        self.last_sync_at: Optional[str] = None
        self.last_summary: str = "아직 동기화 실행 전"
        self.load()

    def load(self) -> None:
        if not self.state_path.exists():
            return
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(raw.get("managed"), dict):
                self.managed = {str(k): dict(v) for k, v in raw["managed"].items() if isinstance(v, dict)}
            if isinstance(raw.get("manually_deleted"), dict):
                self.manually_deleted = {
                    str(k): dict(v) for k, v in raw["manually_deleted"].items() if isinstance(v, dict)
                }
            if isinstance(raw.get("recent_create_timestamps"), list):
                cutoff = time.time() - DISCORD_HOURLY_WINDOW_SEC
                self.recent_create_timestamps = [
                    float(t) for t in raw["recent_create_timestamps"] if isinstance(t, (int, float)) and float(t) >= cutoff
                ]
            self.last_sync_at = raw.get("last_sync_at")
            self.last_summary = str(raw.get("last_summary") or self.last_summary)
        except Exception as e:
            print(f"[bot] 상태 파일 로드 경고 ({self.state_path}): {e}")

    def save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        cutoff = time.time() - DISCORD_HOURLY_WINDOW_SEC
        self.recent_create_timestamps = [t for t in self.recent_create_timestamps if t >= cutoff]
        payload = {
            "managed": self.managed,
            "manually_deleted": self.manually_deleted,
            "recent_create_timestamps": self.recent_create_timestamps,
            "last_sync_at": self.last_sync_at,
            "last_summary": self.last_summary,
        }
        tmp = self.state_path.with_suffix(self.state_path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(self.state_path)

    def record_create_event(self, ts: Optional[float] = None) -> None:
        now = time.time() if ts is None else float(ts)
        cutoff = now - DISCORD_HOURLY_WINDOW_SEC
        self.recent_create_timestamps = [t for t in self.recent_create_timestamps if t >= cutoff]
        self.recent_create_timestamps.append(now)
        self.save()

    def remaining_hourly_create_budget(self, hourly_limit: int = 42) -> int:
        cutoff = time.time() - DISCORD_HOURLY_WINDOW_SEC
        self.recent_create_timestamps = [t for t in self.recent_create_timestamps if t >= cutoff]
        return max(0, int(hourly_limit) - len(self.recent_create_timestamps))

    def next_budget_available_in(self, hourly_limit: int = 42) -> int:
        if self.remaining_hourly_create_budget(hourly_limit) > 0:
            return 0
        if not self.recent_create_timestamps:
            return 0
        oldest = min(self.recent_create_timestamps)
        return max(1, int(round((oldest + DISCORD_HOURLY_WINDOW_SEC) - time.time())))

    def mark_optimized(self, discord_emoji_id: int, optimized_v: int = ANIMATED_OPTIMIZED_VERSION) -> None:
        rec = self.managed.get(str(discord_emoji_id))
        if rec is not None and int(rec.get("optimized_v") or 0) < int(optimized_v):
            rec["optimized_v"] = int(optimized_v)
            self.save()

    def reconcile(self, live_emoji_ids: set[int], *, record_manual_deletes: bool = True) -> list[dict[str, Any]]:
        """Drop stale state entries that were manually deleted from Discord and optionally record them."""
        live_strs = {str(eid) for eid in live_emoji_ids}
        stale_keys = [k for k in self.managed if k not in live_strs]
        removed_recs: list[dict[str, Any]] = []
        now_str = time.strftime("%Y-%m-%d %H:%M:%S")
        for k in stale_keys:
            rec = self.managed.pop(k, None)
            if not isinstance(rec, dict):
                continue
            removed_recs.append(rec)
            sid = str(rec.get("survey_id") or "")
            if record_manual_deletes and sid:
                self.manually_deleted[sid] = {
                    "survey_id": sid,
                    "slug": str(rec.get("slug") or sid),
                    "dn": str(rec.get("dn") or rec.get("slug") or sid),
                    "animated": bool(rec.get("animated", False)),
                    "deleted_at": now_str,
                }
        if stale_keys:
            self.save()
        return removed_recs

    def manually_deleted_ids(self) -> set[str]:
        return set(self.manually_deleted.keys())

    def clear_manually_deleted(self) -> int:
        cnt = len(self.manually_deleted)
        if cnt:
            self.manually_deleted.clear()
            self.save()
        return cnt

    def record_added(
        self,
        discord_emoji_id: int,
        *,
        survey_id: str,
        slug: str,
        dn: str,
        animated: bool,
        optimized_v: int = 3,
    ) -> None:
        self.managed[str(discord_emoji_id)] = {
            "survey_id": survey_id,
            "slug": slug,
            "dn": dn,
            "animated": bool(animated),
            "optimized_v": int(optimized_v),
            "added_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        self.manually_deleted.pop(survey_id, None)
        self.save()

    def record_removed(self, discord_emoji_id: int) -> None:
        if str(discord_emoji_id) in self.managed:
            self.managed.pop(str(discord_emoji_id), None)
            self.save()


# ---------------------------------------------------------------------------
# Emoji Usage Statistics Store (SQLite WAL)
# ---------------------------------------------------------------------------


def extract_custom_emojis_from_text(content: str) -> list[tuple[str, str, bool]]:
    """Extract all custom Discord emoji tags from message content as (emoji_id, name, animated)."""
    if not content or "<" not in content:
        return []
    out: list[tuple[str, str, bool]] = []
    for m in CUSTOM_EMOJI_TAG_RE.finditer(content):
        is_anim = bool(m.group(1))
        name = m.group(2)
        eid = m.group(3)
        out.append((eid, name, is_anim))
    return out


class EmojiUsageStore:
    """Thread-safe SQLite WAL store tracking server custom emoji usage (messages + reactions)."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_schema(self) -> None:
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS emoji_usage (
                    emoji_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    animated INTEGER NOT NULL DEFAULT 0,
                    message_uses INTEGER NOT NULL DEFAULT 0,
                    reaction_uses INTEGER NOT NULL DEFAULT 0,
                    total_uses INTEGER NOT NULL DEFAULT 0,
                    last_used_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_emoji_usage_total
                    ON emoji_usage(total_uses DESC, animated);

                CREATE TABLE IF NOT EXISTS emoji_usage_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            conn.execute(
                "INSERT OR IGNORE INTO emoji_usage_meta(key, value) VALUES ('tracking_started_at', ?)",
                (now,),
            )
            conn.commit()

    def record_message_emojis(self, items: list[tuple[str, str, bool]]) -> None:
        """Increment message_uses & total_uses for every (emoji_id, name, animated) occurrence."""
        if not items:
            return
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        counts: dict[str, tuple[str, int, int]] = {}
        for eid, name, animated in items:
            prev = counts.get(eid)
            if prev is None:
                counts[eid] = (name, 1 if animated else 0, 1)
            else:
                counts[eid] = (name, 1 if animated else 0, prev[2] + 1)
        with self._lock, self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO emoji_usage (emoji_id, name, animated, message_uses, reaction_uses, total_uses, last_used_at)
                VALUES (?, ?, ?, ?, 0, ?, ?)
                ON CONFLICT(emoji_id) DO UPDATE SET
                    name = excluded.name,
                    animated = excluded.animated,
                    message_uses = emoji_usage.message_uses + excluded.message_uses,
                    total_uses = emoji_usage.total_uses + excluded.total_uses,
                    last_used_at = excluded.last_used_at
                """,
                [(eid, name, anim, cnt, cnt, now) for eid, (name, anim, cnt) in counts.items()],
            )
            conn.commit()

    def record_reaction(self, emoji_id: str, name: str, animated: bool) -> None:
        """Increment reaction_uses & total_uses by 1."""
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO emoji_usage (emoji_id, name, animated, message_uses, reaction_uses, total_uses, last_used_at)
                VALUES (?, ?, ?, 0, 1, 1, ?)
                ON CONFLICT(emoji_id) DO UPDATE SET
                    name = excluded.name,
                    animated = excluded.animated,
                    reaction_uses = emoji_usage.reaction_uses + 1,
                    total_uses = emoji_usage.total_uses + 1,
                    last_used_at = excluded.last_used_at
                """,
                (str(emoji_id), name, 1 if animated else 0, now),
            )
            conn.commit()

    def get_summary(self) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_used,
                    COALESCE(SUM(CASE WHEN animated = 0 THEN 1 ELSE 0 END), 0) AS static_used,
                    COALESCE(SUM(CASE WHEN animated = 1 THEN 1 ELSE 0 END), 0) AS animated_used,
                    COALESCE(SUM(total_uses), 0) AS sum_total,
                    COALESCE(SUM(message_uses), 0) AS sum_msg,
                    COALESCE(SUM(reaction_uses), 0) AS sum_react
                FROM emoji_usage
                WHERE total_uses > 0
                """
            ).fetchone()
            meta = conn.execute(
                "SELECT value FROM emoji_usage_meta WHERE key = 'tracking_started_at'"
            ).fetchone()
        return {
            "total_used": int(row["total_used"] or 0),
            "static_used": int(row["static_used"] or 0),
            "animated_used": int(row["animated_used"] or 0),
            "sum_total_uses": int(row["sum_total"] or 0),
            "sum_message_uses": int(row["sum_msg"] or 0),
            "sum_reaction_uses": int(row["sum_react"] or 0),
            "tracking_started_at": meta["value"] if meta else "",
        }

    def get_ranking(self, emoji_type: str = "all", limit: Optional[int] = None) -> list[dict[str, Any]]:
        """Return emojis with total_uses > 0 ordered by total_uses DESC."""
        where = "WHERE total_uses > 0"
        if emoji_type in ("static", "s"):
            where += " AND animated = 0"
        elif emoji_type in ("animated", "a"):
            where += " AND animated = 1"

        sql = f"""
            SELECT emoji_id, name, animated, message_uses, reaction_uses, total_uses, last_used_at
            FROM emoji_usage
            {where}
            ORDER BY total_uses DESC, message_uses DESC, emoji_id ASC
        """
        params: tuple[Any, ...] = ()
        if limit is not None:
            sql += " LIMIT ?"
            params = (max(1, int(limit)),)

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            {
                "emoji_id": str(r["emoji_id"]),
                "name": str(r["name"]),
                "animated": bool(r["animated"]),
                "message_uses": int(r["message_uses"]),
                "reaction_uses": int(r["reaction_uses"]),
                "total_uses": int(r["total_uses"]),
                "last_used_at": str(r["last_used_at"]),
            }
            for r in rows
        ]

    def get_usage_counts_by_survey_id(self, managed: dict[str, dict[str, Any]]) -> dict[str, int]:
        """Map SQLite emoji_usage totals to survey_id via managed Discord emoji IDs (for tie-break weighting)."""
        with self._connect() as conn:
            rows = conn.execute("SELECT emoji_id, total_uses FROM emoji_usage WHERE total_uses > 0").fetchall()
        uses_by_eid = {str(r["emoji_id"]): int(r["total_uses"]) for r in rows}
        out: dict[str, int] = {}
        for discord_id, rec in managed.items():
            sid = str(rec.get("survey_id") or "")
            if not sid:
                continue
            u = uses_by_eid.get(str(discord_id), 0)
            if u > out.get(sid, 0):
                out[sid] = u
        return out

    def build_export_rows(
        self,
        guild_emojis: list["GuildEmojiInfo"],
        *,
        include_unused: bool = True,
    ) -> list[dict[str, Any]]:
        live_by_id = {str(e.id): e for e in guild_emojis}
        used = self.get_ranking("all", limit=None)
        rows: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        for rank, r in enumerate(used, 1):
            eid = r["emoji_id"]
            seen_ids.add(eid)
            live = live_by_id.get(eid)
            rows.append(
                {
                    "rank": rank,
                    "type": "동적 GIF" if r["animated"] else "정적 PNG",
                    "animated": r["animated"],
                    "name": live.name if live else r["name"],
                    "emoji_id": eid,
                    "total_uses": r["total_uses"],
                    "message_uses": r["message_uses"],
                    "reaction_uses": r["reaction_uses"],
                    "on_server": live is not None,
                    "last_used_at": r["last_used_at"],
                }
            )

        if include_unused:
            unused_live = [e for e in guild_emojis if str(e.id) not in seen_ids]
            unused_live.sort(key=lambda e: (e.animated, e.name.lower()))
            for e in unused_live:
                rows.append(
                    {
                        "rank": None,
                        "type": "동적 GIF" if e.animated else "정적 PNG",
                        "animated": e.animated,
                        "name": e.name,
                        "emoji_id": str(e.id),
                        "total_uses": 0,
                        "message_uses": 0,
                        "reaction_uses": 0,
                        "on_server": True,
                        "last_used_at": "",
                    }
                )
        return rows

    def export_csv_bytes(
        self,
        guild_emojis: list["GuildEmojiInfo"],
        *,
        include_unused: bool = True,
    ) -> bytes:
        rows = self.build_export_rows(guild_emojis, include_unused=include_unused)
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(
            [
                "순위",
                "구분",
                "이모지명",
                "이모지ID",
                "총사용횟수",
                "채팅사용",
                "반응사용",
                "현재서버등록",
                "최근사용시각",
            ]
        )
        for r in rows:
            w.writerow(
                [
                    r["rank"] if r["rank"] is not None else "-",
                    r["type"],
                    r["name"],
                    r["emoji_id"],
                    r["total_uses"],
                    r["message_uses"],
                    r["reaction_uses"],
                    "Y" if r["on_server"] else "N",
                    r["last_used_at"],
                ]
            )
        return ("\ufeff" + buf.getvalue()).encode("utf-8")

    def export_json_bytes(
        self,
        guild_name: str,
        guild_emojis: list["GuildEmojiInfo"],
        *,
        include_unused: bool = True,
    ) -> bytes:
        summary = self.get_summary()
        rows = self.build_export_rows(guild_emojis, include_unused=include_unused)
        payload = {
            "guild_name": guild_name,
            "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "tracking_started_at": summary["tracking_started_at"],
            "include_unused": include_unused,
            "summary": {
                **summary,
                "server_emoji_count": len(guild_emojis),
                "exported_rows": len(rows),
            },
            "items": rows,
        }
        return json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")


# ---------------------------------------------------------------------------
# Pure Sync Planning Logic (100% unit-testable without Discord connection)
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class GuildEmojiInfo:
    id: int
    name: str
    animated: bool


@dataclasses.dataclass
class PlannedDelete:
    discord_id: int
    name: str
    survey_id: str
    animated: bool
    reason: str


@dataclasses.dataclass
class PlannedAdd:
    survey_id: str
    slug: str
    dn: str
    animated: bool
    votes: int
    item: dict[str, Any]


@dataclasses.dataclass
class SyncPlan:
    to_delete: list[PlannedDelete]
    to_add: list[PlannedAdd]
    static_quota: int
    animated_quota: int
    static_manual: int
    animated_manual: int
    static_managed: int
    animated_managed: int
    static_eligible: int
    animated_eligible: int
    static_target: int
    animated_target: int
    excluded_manual_deletes: int = 0


def _sanitize_unique_slug(base_slug: str, used_lower: set[str]) -> str:
    s = re.sub(r"[^a-zA-Z0-9_]", "_", (base_slug or "").strip()).strip("_").lower()
    s = re.sub(r"_+", "_", s)
    if len(s) < 2:
        s = f"er_{s or 'e'}"
    s = s[:32].rstrip("_") or "er_emoji"
    if len(s) < 2:
        s = "er_emoji"
    cand = s
    suffix = 2
    while cand.lower() in used_lower or not VALID_DISCORD_EMOJI_NAME_RE.match(cand):
        suf = f"_{suffix}"
        cand = f"{s[: 32 - len(suf)].rstrip('_')}{suf}"
        suffix += 1
    used_lower.add(cand.lower())
    return cand


def compute_sync_plan(
    *,
    ranking: list[dict[str, Any]],
    guild_emojis: list[GuildEmojiInfo],
    managed: dict[str, dict[str, Any]],
    emoji_limit: int,
    min_votes: int = 2,
    max_static: int = 100,
    max_animated: int = 100,
    protected_names: Optional[set[str]] = None,
    excluded_survey_ids: Optional[set[str]] = None,
    usage_counts: Optional[dict[str, int]] = None,
) -> SyncPlan:
    """Compute exact deletes & adds to maintain top-ranked survey emojis while protecting manual emojis.

    On vote ties, keeps already-installed emojis with higher in-server usage first, and deletes
    lower-usage emojis first when slots must be freed.
    """
    prot = {n.lower() for n in (protected_names or set())}
    excl = set(excluded_survey_ids or set())
    usage_map = {str(k): int(v) for k, v in (usage_counts or {}).items()}
    votes_by_sid = {str(it["id"]): int(it.get("votes", 0)) for it in ranking}

    all_deletes: list[PlannedDelete] = []
    all_adds: list[PlannedAdd] = []
    stats: dict[str, dict[str, int]] = {}

    # Track all names that will remain on the server to avoid ugly duplicate shortcodes
    used_names_lower: set[str] = set()

    for is_anim, kind_key, cfg_max in (
        (False, "static", max_static),
        (True, "animated", max_animated),
    ):
        kind_emojis = [e for e in guild_emojis if e.animated == is_anim]
        known_slug_to_sid: dict[str, str] = {}
        for it in ranking:
            if (it.get("t") == "a") != is_anim:
                continue
            sid = str(it.get("id") or "")
            raw_slug = str(it.get("slug") or _discord_emoji_slug(sid, it)).lower()
            if sid and raw_slug:
                known_slug_to_sid.setdefault(raw_slug, sid)

        def _match_known_survey_id(ename: str) -> Optional[str]:
            low = ename.lower()
            if low in known_slug_to_sid:
                return known_slug_to_sid[low]
            m_suf = re.match(r"^(.+)_([2-9]|[1-9]\d+)$", low)
            if m_suf and m_suf.group(1) in known_slug_to_sid:
                return known_slug_to_sid[m_suf.group(1)]
            return None

        # Identify which survey_ids appear 2+ times on the server (e.g. old small + new scaled-up duplicate)
        survey_occurrences: dict[str, list[GuildEmojiInfo]] = {}
        for e in kind_emojis:
            if e.name.lower() in prot:
                continue
            rec = managed.get(str(e.id))
            sid = str(rec.get("survey_id") or "") if rec is not None else (_match_known_survey_id(e.name) or "")
            if sid:
                survey_occurrences.setdefault(sid, []).append(e)

        orphan_dup_by_id: dict[int, str] = {}
        for sid, occs in survey_occurrences.items():
            if len(occs) <= 1:
                continue
            # Keep the single best copy: highest optimized_v first, then tracked over untracked, then newest discord ID
            occs_sorted = sorted(
                occs,
                key=lambda x: (
                    int((managed.get(str(x.id)) or {}).get("optimized_v") or 0),
                    1 if str(x.id) in managed else 0,
                    x.id,
                ),
                reverse=True,
            )
            for dup in occs_sorted[1:]:
                if str(dup.id) not in managed:
                    orphan_dup_by_id[dup.id] = sid

        bot_owned: list[GuildEmojiInfo] = []
        manual_protected: list[GuildEmojiInfo] = []
        orphan_deletes_kind: list[PlannedDelete] = []
        for e in kind_emojis:
            rec = managed.get(str(e.id))
            if rec is not None and e.name.lower() not in prot:
                bot_owned.append(e)
            elif e.id in orphan_dup_by_id:
                orphan_deletes_kind.append(
                    PlannedDelete(
                        discord_id=e.id,
                        name=e.name,
                        survey_id=orphan_dup_by_id[e.id],
                        animated=is_anim,
                        reason="중복 이모지 정리 (구버전 제거)",
                    )
                )
            else:
                manual_protected.append(e)
                used_names_lower.add(e.name.lower())

        # Prefer highest optimized_v and newest discord_id first so duplicates keep the newly scaled-up emoji
        bot_owned.sort(
            key=lambda x: (
                int((managed.get(str(x.id)) or {}).get("optimized_v") or 0),
                x.id,
            ),
            reverse=True,
        )

        quota = max(0, min(cfg_max, emoji_limit - len(manual_protected)))
        current_managed_sids = {
            str(managed[str(e.id)].get("survey_id") or "")
            for e in bot_owned
            if str(e.id) in managed
        }

        eligible = [
            it
            for it in ranking
            if (it.get("t") == "a") == is_anim
            and int(it.get("votes", 0)) >= min_votes
            and str(it.get("id")) not in excl
        ]
        # Highest votes first; on ties keep already-installed emojis with higher server usage first
        eligible.sort(
            key=lambda x: (
                -int(x.get("votes", 0)),
                0 if str(x.get("id", "")) in current_managed_sids else 1,
                -usage_map.get(str(x.get("id", "")), 0),
                str(x.get("id", "")),
            )
        )
        targets = eligible[:quota]
        target_by_sid = {str(it["id"]): it for it in targets}

        kept_sids: set[str] = set()
        deletes_kind: list[PlannedDelete] = list(orphan_deletes_kind)
        for e in bot_owned:
            rec = managed[str(e.id)]
            sid = str(rec.get("survey_id") or "")
            if sid in target_by_sid and sid not in kept_sids:
                kept_sids.add(sid)
                used_names_lower.add(e.name.lower())
            else:
                v = votes_by_sid.get(sid, 0)
                u = usage_map.get(sid, 0)
                if sid in kept_sids:
                    reason = "중복 항목 정리 (구버전 제거)"
                elif v < min_votes:
                    reason = f"득표수 {v}표 (최소 {min_votes}표 미만, 사용 {u}회)"
                else:
                    reason = f"상위 {quota}위 밖 ({v}표, 사용 {u}회)"
                deletes_kind.append(
                    PlannedDelete(
                        discord_id=e.id,
                        name=e.name,
                        survey_id=sid,
                        animated=is_anim,
                        reason=reason,
                    )
                )

        # Delete lowest-voted first; within same vote count, delete lowest server usage first
        deletes_kind.sort(
            key=lambda d: (
                votes_by_sid.get(d.survey_id, 0),
                usage_map.get(d.survey_id, 0),
                d.name,
            )
        )
        all_deletes.extend(deletes_kind)

        # Add missing target emojis in highest-votes-first order
        for it in targets:
            sid = str(it["id"])
            if sid in kept_sids:
                continue
            raw_slug = str(it.get("slug") or _discord_emoji_slug(sid, it))
            slug = _sanitize_unique_slug(raw_slug, used_names_lower)
            all_adds.append(
                PlannedAdd(
                    survey_id=sid,
                    slug=slug,
                    dn=str(it.get("dn") or it.get("n") or sid),
                    animated=is_anim,
                    votes=int(it.get("votes", 0)),
                    item=it,
                )
            )

        stats[kind_key] = {
            "quota": quota,
            "manual": len(manual_protected),
            "managed": len(bot_owned),
            "eligible": len(eligible),
            "target": len(targets),
        }

    # Global add ordering: highest votes first across static & animated
    all_adds.sort(key=lambda a: (-a.votes, a.animated, a.survey_id))

    return SyncPlan(
        to_delete=all_deletes,
        to_add=all_adds,
        static_quota=stats["static"]["quota"],
        animated_quota=stats["animated"]["quota"],
        static_manual=stats["static"]["manual"],
        animated_manual=stats["animated"]["manual"],
        static_managed=stats["static"]["managed"],
        animated_managed=stats["animated"]["managed"],
        static_eligible=stats["static"]["eligible"],
        animated_eligible=stats["animated"]["eligible"],
        static_target=stats["static"]["target"],
        animated_target=stats["animated"]["target"],
        excluded_manual_deletes=len(excl),
    )


# ---------------------------------------------------------------------------
# Survey Data & Discord-Ready Image Resolution
# ---------------------------------------------------------------------------


def fetch_live_ranking(cfg: BotConfig, survey_dir: Path = DEFAULT_SURVEY_DIR) -> tuple[list[dict[str, Any]], str]:
    """Fetch live ranking from survey HTTP API, falling back to local SQLite DB."""
    if cfg.survey_server_url:
        url = f"{cfg.survey_server_url}/api/admin/overview"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "ER-Emoji-DiscordBot/1.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                ov = json.loads(resp.read().decode("utf-8"))
            ranking = ov.get("ranking")
            if isinstance(ranking, list):
                # Merge custom_emojis extra fields (e.g. discord_p) if present
                custom_by_id = {c["id"]: c for c in (ov.get("custom_emojis") or []) if isinstance(c, dict) and c.get("id")}
                for r in ranking:
                    c = custom_by_id.get(r.get("id"))
                    if c:
                        r.setdefault("discord_p", c.get("discord_p") or c.get("p") or "")
                        if not r.get("p") and c.get("p"):
                            r["p"] = c["p"]
                return (ranking, f"HTTP ({cfg.survey_server_url})")
        except Exception as e:
            print(f"[bot] HTTP 조회 실패 ({url}): {e} — 로컬 SQLite DB로 폴백 시도")

    # Fallback: read directly from local SQLite DB
    db_candidates = [
        cfg.resolve_path(cfg.db_path),
        DEFAULT_DB_PATH,
        PROJECT_ROOT / "data" / "survey_synced.db",
    ]
    db_file = next((p for p in db_candidates if p.exists()), None)
    if db_file is None:
        raise FileNotFoundError(
            f"설문 서버({cfg.survey_server_url})에 연결할 수 없고 로컬 DB({cfg.db_path})도 찾을 수 없습니다."
        )

    emojis_json = survey_dir / "data" / "emojis.json"
    meta: dict[str, dict[str, Any]] = {}
    if emojis_json.exists():
        raw = json.loads(emojis_json.read_text(encoding="utf-8"))
        for it in raw.get("items", []):
            meta[it["id"]] = it

    conn = sqlite3.connect(str(db_file), timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        try:
            for r in conn.execute("SELECT * FROM custom_emojis").fetchall():
                meta[r["id"]] = {
                    "id": r["id"],
                    "dn": r["full_display_name"],
                    "slug": r["slug"],
                    "t": r["emoji_type"],
                    "p": r["file_path"],
                    "th": r["thumb_path"],
                    "discord_p": r["discord_path"],
                    "custom": True,
                }
        except sqlite3.OperationalError:
            pass

        rows = conn.execute(
            """
            SELECT emoji_id, emoji_type, COUNT(*) AS votes
            FROM votes
            GROUP BY emoji_id, emoji_type
            ORDER BY votes DESC, emoji_id ASC
            """
        ).fetchall()
    finally:
        conn.close()

    out: list[dict[str, Any]] = []
    for r in rows:
        eid = r["emoji_id"]
        m = meta.get(eid, {})
        out.append(
            {
                "id": eid,
                "t": r["emoji_type"],
                "votes": int(r["votes"]),
                "dn": m.get("dn", m.get("n", eid)),
                "slug": m.get("slug", _discord_emoji_slug(eid, m)),
                "p": m.get("p", ""),
                "th": m.get("th", ""),
                "discord_p": m.get("discord_p", ""),
                "custom": bool(m.get("custom", False)),
            }
        )
    return (out, f"SQLite ({db_file.name})")


def _fetch_remote_asset_bytes(server_url: str, rel_path: str) -> Optional[bytes]:
    if not server_url or not rel_path:
        return None
    clean = rel_path.lstrip("/").replace("\\", "/")
    url = f"{server_url.rstrip('/')}/{urllib.parse.quote(clean, safe='/')}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "ER-Emoji-DiscordBot/1.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            blob = resp.read()
            return blob if blob else None
    except Exception:
        return None


def _convert_animated_bytes_to_discord_gif(
    raw: bytes,
    max_bytes: int = DISCORD_MAX_BYTES,
    trim_transparent: bool = True,
) -> bytes:
    """Convert any animated GIF/WebP image bytes into a Discord-compliant 128x128 <=250KB GIF."""
    rgba_frames: list[Image.Image] = []
    durations: list[int] = []
    with Image.open(io.BytesIO(raw)) as im:
        fmt = (im.format or "").upper()
        w, h = im.size
        if fmt == "GIF" and not trim_transparent and len(raw) <= max_bytes and w == h >= DISCORD_EMOJI_SIZE:
            return raw
        n = int(getattr(im, "n_frames", 1) or 1)
        for i in range(n):
            im.seek(i)
            rgba_frames.append(im.convert("RGBA"))
            durations.append(max(20, int(im.info.get("duration", 40) or 40)))

    if fmt == "GIF" and len(raw) <= max_bytes and w == h >= DISCORD_EMOJI_SIZE:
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
    return gif_bytes


def inspect_animated_source_metrics(
    item: dict[str, Any],
    *,
    survey_dir: Path = DEFAULT_SURVEY_DIR,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    survey_server_url: str = "",
) -> Optional[dict[str, Any]]:
    """Inspect source animated emoji dimensions, frame count, and alpha fill ratio."""
    eid = str(item.get("id") or "")
    if not eid:
        return None
    is_custom = bool(item.get("custom"))
    rel_p = str(item.get("p") or "").lstrip("/")
    rel_discord = str(item.get("discord_p") or rel_p).lstrip("/")

    raw: Optional[bytes] = None
    if is_custom and rel_discord:
        fp = survey_dir / rel_discord
        raw = fp.read_bytes() if fp.exists() else _fetch_remote_asset_bytes(survey_server_url, rel_discord)
    if raw is None:
        orig_gif = output_dir / "animated" / "gif" / f"{eid}.gif"
        if orig_gif.exists():
            raw = orig_gif.read_bytes()
    if raw is None:
        webp_rel = rel_p or f"assets/animated/{eid}.webp"
        webp_fp = survey_dir / webp_rel
        raw = webp_fp.read_bytes() if webp_fp.exists() else _fetch_remote_asset_bytes(survey_server_url, webp_rel)
    if not raw:
        return None

    rgba_frames: list[Image.Image] = []
    with Image.open(io.BytesIO(raw)) as im:
        w, h = im.size
        n = int(getattr(im, "n_frames", 1) or 1)
        for i in range(n):
            im.seek(i)
            rgba_frames.append(im.convert("RGBA"))
    _, fill_ratio, _ = _measure_frames_union_bbox(rgba_frames)
    return {"w": w, "h": h, "n_frames": n, "fill_ratio": fill_ratio}


def _convert_static_bytes_to_discord_png(raw: bytes, max_bytes: int = DISCORD_MAX_BYTES) -> bytes:
    """Convert any static image bytes into a Discord-compliant <=250KB PNG."""
    with Image.open(io.BytesIO(raw)) as im:
        fmt = (im.format or "").upper()
        w, h = im.size
        if fmt == "PNG" and len(raw) <= max_bytes and w <= 256 and h <= 256:
            return raw
        rgba = im.convert("RGBA")
        # Fit cleanly inside 128x128 preserving aspect ratio
        if w != h:
            side = max(w, h)
            sq = Image.new("RGBA", (side, side), (0, 0, 0, 0))
            sq.paste(rgba, ((side - w) // 2, (side - h) // 2), rgba)
            rgba = sq
        png_bytes, _ = _encode_discord_png(rgba, max_bytes=max_bytes)
        return png_bytes


def load_discord_emoji_bytes(
    item: dict[str, Any],
    *,
    survey_dir: Path = DEFAULT_SURVEY_DIR,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    survey_server_url: str = "",
) -> bytes:
    """Resolve and compress an emoji item to Discord-compliant <=250KB PNG or GIF bytes."""
    eid = str(item["id"])
    is_anim = item.get("t") == "a"
    is_custom = bool(item.get("custom"))
    rel_p = str(item.get("p") or "").lstrip("/")
    rel_discord = str(item.get("discord_p") or rel_p).lstrip("/")

    if is_anim:
        # 1. Custom animated GIF (preserve user's explicit square crop-editor framing)
        if is_custom and rel_discord:
            fp = survey_dir / rel_discord
            if fp.exists():
                return _compress_gif_for_discord(fp, max_bytes=DISCORD_MAX_BYTES, trim_transparent=False)
            remote = _fetch_remote_asset_bytes(survey_server_url, rel_discord)
            if remote:
                return _convert_animated_bytes_to_discord_gif(
                    remote, max_bytes=DISCORD_MAX_BYTES, trim_transparent=False
                )

        # 2. High-quality original extracted GIF from output/ (Desktop)
        orig_gif = output_dir / "animated" / "gif" / f"{eid}.gif"
        if orig_gif.exists():
            return _compress_gif_for_discord(orig_gif, max_bytes=DISCORD_MAX_BYTES, trim_transparent=True)

        # 3. Animated WebP from survey/assets/animated/ (Laptop or remote) -> encode to Discord GIF
        webp_rel = rel_p or f"assets/animated/{eid}.webp"
        webp_fp = survey_dir / webp_rel
        if webp_fp.exists():
            return _convert_animated_bytes_to_discord_gif(
                webp_fp.read_bytes(), max_bytes=DISCORD_MAX_BYTES, trim_transparent=True
            )
        remote = _fetch_remote_asset_bytes(survey_server_url, webp_rel)
        if remote:
            return _convert_animated_bytes_to_discord_gif(
                remote, max_bytes=DISCORD_MAX_BYTES, trim_transparent=True
            )

        raise FileNotFoundError(f"동적 이모지 이미지 파일을 찾을 수 없습니다: {eid}")

    # Static emoji
    if is_custom and rel_p:
        fp = survey_dir / rel_p
        if fp.exists():
            return _compress_png_for_discord(fp, max_bytes=DISCORD_MAX_BYTES)
        remote = _fetch_remote_asset_bytes(survey_server_url, rel_p)
        if remote:
            return _convert_static_bytes_to_discord_png(remote, max_bytes=DISCORD_MAX_BYTES)

    orig_png = output_dir / "static" / f"{eid}.png"
    if orig_png.exists():
        return _compress_png_for_discord(orig_png, max_bytes=DISCORD_MAX_BYTES)

    static_rel = rel_p or f"assets/static/{eid}.png"
    static_fp = survey_dir / static_rel
    if static_fp.exists():
        return _compress_png_for_discord(static_fp, max_bytes=DISCORD_MAX_BYTES)

    remote = _fetch_remote_asset_bytes(survey_server_url, static_rel)
    if remote:
        return _convert_static_bytes_to_discord_png(remote, max_bytes=DISCORD_MAX_BYTES)

    raise FileNotFoundError(f"정적 이모지 이미지 파일을 찾을 수 없습니다: {eid}")


# ---------------------------------------------------------------------------
# Discord Bot Client & Slash Commands
# ---------------------------------------------------------------------------


def _ask_yes_no_console(prompt_text: str, default: bool = False) -> bool:
    """Prompt the operator in console for a Y/N choice (safe fallback to default if non-interactive)."""
    if not sys.stdin or not sys.stdin.isatty():
        return default
    while True:
        try:
            ans = input(prompt_text).strip().lower()
        except (EOFError, KeyboardInterrupt):
            return default
        if not ans:
            return default
        if ans in ("y", "yes", "ㅇ", "예", "네"):
            return True
        if ans in ("n", "no", "ㄴ", "아니오", "아니요"):
            return False
        print("  Y 또는 N 을 입력해주세요.")


def _run_bot(config_path: Path, cli_dry_run: bool = False, readd_deleted_mode: str = "no") -> int:
    try:
        import discord
        from discord import app_commands
        from discord.ext import tasks
    except ImportError:
        print("[error] discord.py가 설치되어 있지 않습니다.")
        print('        실행: ".venv\\Scripts\\python.exe" -m pip install "discord.py>=2.4.0"')
        return 1

    # Expose discord & app_commands in module globals so `from __future__ import annotations`
    # resolves parameter annotations like `app_commands.Range[int, 1, 500]` cleanly.
    globals()["discord"] = discord
    globals()["app_commands"] = app_commands

    if not config_path.exists():
        example = PROJECT_ROOT / "discord_bot.example.json"
        if example.exists():
            config_path.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
        else:
            BotConfig().save(config_path)
        print("=" * 68)
        print(f"  [안내] 설정 파일이 생성되었습니다: {config_path}")
        print("  파일을 열어 아래 2가지를 입력한 뒤 다시 실행해주세요:")
        print("    1. bot_token      : Discord Developer Portal에서 발급한 봇 토큰")
        print("    2. guild_id       : 이모지를 관리할 디스코드 서버 ID (숫자)")
        print("    3. log_channel_id : (선택) 추가/삭제 알림을 보낼 채널 ID (0이면 비활성)")
        print("=" * 68)
        return 1

    cfg = BotConfig.load(config_path)
    if cli_dry_run:
        cfg.dry_run = True

    if not cfg.bot_token or "여기에_" in cfg.bot_token:
        print(f"[error] {config_path} 의 bot_token 이 설정되지 않았습니다.")
        return 1
    if cfg.guild_id <= 0:
        print(f"[error] {config_path} 의 guild_id (디스코드 서버 ID)가 설정되지 않았습니다.")
        return 1

    state = ManagedStateStore(cfg.resolve_path(cfg.managed_state_path))
    usage = EmojiUsageStore(cfg.resolve_path(cfg.usage_db_path))

    class EmojiSyncBot(discord.Client):
        def __init__(self, *, enable_message_content: bool = True) -> None:
            intents = discord.Intents.default()
            intents.guilds = True
            intents.emojis_and_stickers = True
            intents.guild_messages = True
            intents.guild_reactions = True
            intents.message_content = enable_message_content
            super().__init__(intents=intents)
            self.tree = app_commands.CommandTree(self)
            self.sync_lock = asyncio.Lock()
            self.cfg = cfg
            self.state = state
            self.usage = usage
            self.config_path = config_path
            self.readd_deleted_mode = readd_deleted_mode
            self.readd_manually_deleted = False
            self.message_usage_enabled = enable_message_content
            self._startup_checked = False
            self._anim_metrics_cache: dict[str, dict[str, Any]] = {}

        async def _get_anim_metrics(self, sid: str, item: dict[str, Any]) -> Optional[dict[str, Any]]:
            cached = self._anim_metrics_cache.get(sid)
            if cached is not None:
                return cached
            m = await asyncio.to_thread(
                inspect_animated_source_metrics,
                item,
                survey_server_url=self.cfg.survey_server_url,
            )
            if m is not None:
                self._anim_metrics_cache[sid] = m
            return m

        async def on_message(self, message: discord.Message) -> None:
            if not self.message_usage_enabled:
                return
            if message.author.bot or message.guild is None or message.guild.id != self.cfg.guild_id:
                return
            if not message.content:
                return
            extracted = extract_custom_emojis_from_text(message.content)
            if not extracted:
                return
            guild_emoji_map = {str(e.id): e for e in message.guild.emojis}
            matched: list[tuple[str, str, bool]] = []
            for eid, name, is_anim in extracted:
                live = guild_emoji_map.get(eid)
                if live is not None:
                    matched.append((eid, live.name, live.animated))
            if matched:
                await asyncio.to_thread(self.usage.record_message_emojis, matched)

        async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
            if payload.guild_id != self.cfg.guild_id or payload.emoji.id is None:
                return
            if self.user and payload.user_id == self.user.id:
                return
            if payload.member and payload.member.bot:
                return
            guild = self.get_guild(self.cfg.guild_id)
            if guild is None:
                return
            live = discord.utils.get(guild.emojis, id=payload.emoji.id)
            if live is None:
                return
            await asyncio.to_thread(self.usage.record_reaction, str(live.id), live.name, live.animated)

        async def setup_hook(self) -> None:
            guild_obj = discord.Object(id=self.cfg.guild_id)
            self.tree.copy_global_to(guild=guild_obj)
            try:
                synced = await self.tree.sync(guild=guild_obj)
                print(f"[bot] 길드({self.cfg.guild_id}) 슬래시 명령어 {len(synced)}개 등록 완료")
            except Exception as e:
                print(f"[bot] 슬래시 명령어 등록 경고: {e}")

        async def _handle_startup_manual_deletes(self, guild: Optional[discord.Guild]) -> None:
            """Reconcile manually deleted emojis on startup (default: do NOT re-add and do NOT prompt)."""
            if guild is not None:
                try:
                    live_emojis = await guild.fetch_emojis()
                    self.state.reconcile(
                        {e.id for e in live_emojis},
                        record_manual_deletes=(self.readd_deleted_mode != "yes"),
                    )
                except Exception as e:
                    print(f"[bot] 초기 이모지 목록 확인 경고: {e}")

            items = list(self.state.manually_deleted.values())
            if self.readd_deleted_mode == "yes":
                readd = True
                print("[bot] 실행 옵션(--readd-deleted yes)에 따라 수동 삭제된 이모지를 재추가합니다.")
            elif self.readd_deleted_mode == "ask":
                prompt_msg = (
                    f"  ▶ 수동 삭제된 이모지 {len(items)}개를 다시 추가할까요? (Y/N, 기본 N): "
                    if items
                    else "  ▶ 수동 삭제된 이모지 자동 재추가 옵션을 켤까요? (Y/N, 기본 N): "
                )
                readd = await asyncio.to_thread(_ask_yes_no_console, prompt_msg, False)
            else:
                readd = False

            self.readd_manually_deleted = bool(readd)
            if readd:
                cleared = self.state.clear_manually_deleted()
                print(f"[bot] 수동 삭제 재추가 ON (제외 목록 {cleared}개 해제)")
            else:
                if items:
                    print(
                        f"[bot] 수동 삭제된 이모지 {len(items)}개는 자동 재추가하지 않습니다. "
                        "(복구하려면 디스코드에서 /emoji-readd-deleted 명령어를 사용하세요)"
                    )
                else:
                    print("[bot] 수동 삭제 자동 재추가: OFF (필요 시 /emoji-readd-deleted 명령어로 복구 가능)")

        async def on_ready(self) -> None:
            print("=" * 68)
            print(f"  디스코드 이모지 자동 동기화 봇 로그인 완료: {self.user} (ID: {self.user.id})")
            guild = self.get_guild(self.cfg.guild_id)
            if guild is None:
                print(f"  [경고] 서버 ID {self.cfg.guild_id} 를 찾을 수 없습니다. 봇이 해당 서버에 초대되었는지 확인하세요!")
            else:
                print(f"  ▶ 대상 서버       : {guild.name} (ID: {guild.id}, 서버 슬롯 한도: 정적 {guild.emoji_limit} / 동적 {guild.emoji_limit})")
                if self.cfg.log_channel_id > 0:
                    lch = guild.get_channel_or_thread(self.cfg.log_channel_id)
                    if lch is None:
                        try:
                            lch = await self.fetch_channel(self.cfg.log_channel_id)
                        except discord.Forbidden:
                            print(f"  [경고] 로그 채널({self.cfg.log_channel_id}) 접근 권한 없음 (403 Missing Access) — 비공개 채널이라면 채널 권한에 봇을 추가해주세요!")
                            lch = None
                        except Exception as e:
                            print(f"  [경고] 로그 채널({self.cfg.log_channel_id}) 조회 실패: {e}")
                            lch = None
                    if lch is not None:
                        print(f"  ▶ 로그 채널       : #{getattr(lch, 'name', lch.id)} (ID: {lch.id})")
            print(f"  ▶ 설문 데이터     : {self.cfg.survey_server_url} (폴백: {self.cfg.db_path})")
            usage_mode = "채팅 + 반응 실시간 집계 중" if self.message_usage_enabled else "반응 실시간 집계 중 (Message Content Intent 비활성)"
            print(f"  ▶ 사용 통계 DB    : {self.usage.db_path} ({usage_mode})")
            print(f"  ▶ 동기화 기준     : 최소 {self.cfg.min_votes}표 이상 · 상위 정적 {self.cfg.max_static} / 동적 {self.cfg.max_animated}")
            print(
                f"  ▶ 자동 동기화     : {'ON' if self.cfg.auto_sync_enabled else 'OFF'} "
                f"({self.cfg.sync_interval_sec}초 주기, 1회 최대 추가 {self.cfg.max_adds_per_sync}개, "
                f"시간당 업로드 한도 {self.cfg.hourly_create_limit}개)"
            )
            print(
                f"  ▶ 자동 크기최적화 : {'ON' if self.cfg.auto_refresh_animated else 'OFF'} "
                f"(동적 v{ANIMATED_OPTIMIZED_VERSION}, 1회 최대 {self.cfg.max_refreshes_per_sync}개 자동 교체)"
            )
            if self.cfg.dry_run:
                print("  ▶ 모드            : DRY-RUN (실제 서버 이모지를 수정하지 않음)")
            print("=" * 68)

            if not self._startup_checked:
                self._startup_checked = True
                target_guild = guild or await self._get_target_guild()
                await self._handle_startup_manual_deletes(target_guild)

            if not self.auto_sync_loop.is_running():
                self.auto_sync_loop.change_interval(seconds=self.cfg.sync_interval_sec)
                self.auto_sync_loop.start()

        async def _get_target_guild(self) -> Optional[discord.Guild]:
            guild = self.get_guild(self.cfg.guild_id)
            if guild is None:
                try:
                    guild = await self.fetch_guild(self.cfg.guild_id)
                except Exception:
                    return None
            return guild

        async def _send_log_embed(self, guild: discord.Guild, title: str, desc: str, color: int = 0x38BDF8) -> None:
            if self.cfg.log_channel_id <= 0:
                return
            ch = guild.get_channel_or_thread(self.cfg.log_channel_id)
            if ch is None:
                try:
                    ch = await self.fetch_channel(self.cfg.log_channel_id)
                except discord.Forbidden:
                    print(
                        f"[bot] 로그 채널({self.cfg.log_channel_id}) 접근 거부 (403 Missing Access) — "
                        "비공개 채널인 경우 채널 편집 > 권한에서 봇 역할에 '채널 보기 / 메시지 보내기 / 링크 임베드'를 허용해주세요."
                    )
                    return
                except Exception as e:
                    print(f"[bot] 로그 채널({self.cfg.log_channel_id}) 조회 실패: {e}")
                    return
            if isinstance(ch, discord.abc.Messageable):
                try:
                    emb = discord.Embed(title=title, description=desc[:4000], color=color)
                    emb.set_footer(text=f"ER Emoji Survey Auto-Sync · {time.strftime('%Y-%m-%d %H:%M:%S')}")
                    await ch.send(embed=emb)
                except Exception as e:
                    print(f"[bot] 로그 채널 전송 실패: {e}")
            else:
                print(f"[bot] 로그 채널({self.cfg.log_channel_id})은 메시지를 보낼 수 없는 채널 유형입니다.")

        async def execute_sync(
            self,
            *,
            dry_run: bool = False,
            triggered_by: str = "auto",
            max_adds_override: Optional[int] = None,
        ) -> dict[str, Any]:
            if self.sync_lock.locked():
                return {"ok": False, "busy": True, "message": "이미 동기화가 진행 중입니다."}

            async with self.sync_lock:
                guild = await self._get_target_guild()
                if guild is None:
                    return {"ok": False, "message": f"서버(ID: {self.cfg.guild_id})를 찾을 수 없습니다."}

                try:
                    live_emojis = await guild.fetch_emojis()
                except Exception as e:
                    return {"ok": False, "message": f"서버 이모지 목록 조회 실패: {e}"}

                pruned = self.state.reconcile(
                    {e.id for e in live_emojis},
                    record_manual_deletes=not self.readd_manually_deleted,
                )
                if pruned:
                    names_preview = ", ".join(f":{r.get('slug') or r.get('survey_id')}:" for r in pruned[:5])
                    more = f" 외 {len(pruned) - 5}건" if len(pruned) > 5 else ""
                    if self.readd_manually_deleted:
                        print(f"[sync] 수동 삭제된 이모지 {len(pruned)}건 감지 → 재추가 ON 옵션으로 재등록 예정 ({names_preview}{more})")
                    else:
                        print(f"[sync] 수동 삭제된 이모지 {len(pruned)}건 감지 → 자동 재추가 제외 등록 ({names_preview}{more})")

                try:
                    ranking, source_desc = await asyncio.to_thread(fetch_live_ranking, self.cfg)
                except Exception as e:
                    return {"ok": False, "message": f"설문 순위 조회 실패: {e}"}

                guild_infos = [GuildEmojiInfo(id=e.id, name=e.name, animated=e.animated) for e in live_emojis]
                emoji_by_id = {e.id: e for e in live_emojis}
                usage_counts = await asyncio.to_thread(
                    self.usage.get_usage_counts_by_survey_id, self.state.managed
                )

                plan = compute_sync_plan(
                    ranking=ranking,
                    guild_emojis=guild_infos,
                    managed=self.state.managed,
                    emoji_limit=guild.emoji_limit,
                    min_votes=self.cfg.min_votes,
                    max_static=self.cfg.max_static,
                    max_animated=self.cfg.max_animated,
                    protected_names=set(self.cfg.protected_names),
                    excluded_survey_ids=self.state.manually_deleted_ids(),
                    usage_counts=usage_counts,
                )

                if dry_run:
                    pending_refresh_cnt = 0
                    if self.cfg.auto_refresh_animated:
                        item_by_sid_dry = {str(it["id"]): it for it in ranking}
                        for e in live_emojis:
                            if not e.animated:
                                continue
                            rec = self.state.managed.get(str(e.id))
                            if not rec or int(rec.get("optimized_v") or 0) >= ANIMATED_OPTIMIZED_VERSION:
                                continue
                            sid = str(rec.get("survey_id") or "")
                            it = item_by_sid_dry.get(sid)
                            if it and not bool(it.get("custom")):
                                pending_refresh_cnt += 1
                    return {
                        "ok": True,
                        "dry_run": True,
                        "source": source_desc,
                        "plan": plan,
                        "deleted": [],
                        "added": [],
                        "refreshed": [],
                        "pending_refreshes": pending_refresh_cnt,
                        "deferred_adds": 0,
                        "errors": [],
                    }

                deleted_log: list[str] = []
                added_log: list[str] = []
                refreshed_log: list[str] = []
                errors: list[str] = []

                # 1. Decide this tick's add batch FIRST, respecting Discord's 50/hr creation rate limit
                add_cap = max_adds_override if max_adds_override is not None else self.cfg.max_adds_per_sync
                remaining_budget = self.state.remaining_hourly_create_budget(self.cfg.hourly_create_limit)
                effective_add_cap = min(add_cap, remaining_budget)
                batch_adds = plan.to_add[:effective_add_cap]
                deferred_adds = max(0, len(plan.to_add) - len(batch_adds))

                need_del_s = max(
                    0,
                    plan.static_managed + sum(1 for a in batch_adds if not a.animated) - plan.static_quota,
                )
                need_del_a = max(
                    0,
                    plan.animated_managed + sum(1 for a in batch_adds if a.animated) - plan.animated_quota,
                )
                batch_deletes: list[PlannedDelete] = []
                rank_del_s = 0
                rank_del_a = 0
                for d in plan.to_delete:
                    is_rank_drop = d.reason.startswith("상위 ")
                    if not is_rank_drop:
                        batch_deletes.append(d)
                    elif d.animated:
                        if rank_del_a < need_del_a:
                            batch_deletes.append(d)
                            rank_del_a += 1
                    else:
                        if rank_del_s < need_del_s:
                            batch_deletes.append(d)
                            rank_del_s += 1

                deleted_discord_ids: set[int] = set()
                for d in batch_deletes:
                    em = emoji_by_id.get(d.discord_id)
                    if em is None:
                        self.state.record_removed(d.discord_id)
                        continue
                    try:
                        await em.delete(reason=f"ER Survey Auto-Sync: {d.reason}")
                        self.state.record_removed(d.discord_id)
                        deleted_discord_ids.add(d.discord_id)
                        kind = "동적" if d.animated else "정적"
                        deleted_log.append(f"`:{d.name}:` ({kind}, {d.reason})")
                        print(f"[sync] DELETE :{d.name}: ({kind}) — {d.reason}")
                        await asyncio.sleep(1.2)
                    except discord.Forbidden:
                        msg = "권한 부족: 봇에 '이모지 및 스티커 관리(Manage Expressions)' 권한이 필요합니다."
                        errors.append(msg)
                        print(f"[sync] {msg}")
                        break
                    except Exception as e:
                        errors.append(f"삭제 실패 :{d.name}: ({e})")
                        print(f"[sync] DELETE 실패 :{d.name}: {e}")

                # 2. Add top-ranked missing emojis (highest votes first, capped by hourly rate-limit budget)
                rate_limited = False
                for a in batch_adds:
                    try:
                        img_bytes = await asyncio.to_thread(
                            load_discord_emoji_bytes,
                            a.item,
                            survey_server_url=self.cfg.survey_server_url,
                        )
                        created = await guild.create_custom_emoji(
                            name=a.slug,
                            image=img_bytes,
                            reason=f"ER Survey Auto-Sync [{a.survey_id}] ({a.votes}표)",
                        )
                        self.state.record_added(
                            created.id,
                            survey_id=a.survey_id,
                            slug=created.name,
                            dn=a.dn,
                            animated=created.animated,
                            optimized_v=ANIMATED_OPTIMIZED_VERSION,
                        )
                        self.state.record_create_event()
                        kind = "동적" if a.animated else "정적"
                        added_log.append(f"{created} `:{created.name}:` ({kind}, {a.votes}표)")
                        print(f"[sync] ADD :{created.name}: ({kind}, {a.votes}표, {len(img_bytes)/1024:.1f}KB)")
                        await asyncio.sleep(2.0)
                    except discord.Forbidden:
                        msg = "권한 부족: 봇에 '이모지 및 스티커 관리(Manage Expressions)' 권한이 필요합니다."
                        errors.append(msg)
                        print(f"[sync] {msg}")
                        break
                    except discord.HTTPException as e:
                        if e.status == 429:
                            rate_limited = True
                            errors.append("디스코드 시간당 업로드 제한(429) — 다음 주기에 자동 재개합니다.")
                            print(f"[sync] ADD 429 레이트 리밋 도달 — 이번 주기 추가 중단")
                            break
                        if e.code == 30008:
                            errors.append(f"슬롯 초과(:{a.slug}:) — 다음 주기에 재정리합니다.")
                        else:
                            errors.append(f"추가 실패 :{a.slug}: (HTTP {e.status} / {e.text})")
                        print(f"[sync] ADD HTTP 오류 :{a.slug}: {e}")
                    except Exception as e:
                        errors.append(f"추가 실패 :{a.slug}: ({e})")
                        print(f"[sync] ADD 실패 :{a.slug}: {e}")

                # 3. Auto-refresh existing bot-managed animated emojis (v < 3) within remaining hourly budget
                pending_refreshes = 0
                if self.cfg.auto_refresh_animated and not rate_limited and deferred_adds == 0:
                    refresh_budget = min(
                        self.cfg.max_refreshes_per_sync,
                        self.state.remaining_hourly_create_budget(self.cfg.hourly_create_limit),
                    )
                    if refresh_budget > 0:
                        item_by_sid = {str(it["id"]): it for it in ranking}
                        refresh_candidates: list[tuple[float, int, Any, str, dict[str, Any], str]] = []
                        for e in live_emojis:
                            if not e.animated or e.id in deleted_discord_ids:
                                continue
                            rec = self.state.managed.get(str(e.id))
                            if not rec or int(rec.get("optimized_v") or 0) >= ANIMATED_OPTIMIZED_VERSION:
                                continue
                            sid = str(rec.get("survey_id") or "")
                            item = item_by_sid.get(sid)
                            if not item or bool(item.get("custom")):
                                self.state.mark_optimized(e.id, ANIMATED_OPTIMIZED_VERSION)
                                continue
                            metrics = await self._get_anim_metrics(sid, item)
                            if not metrics:
                                continue
                            fill_r = float(metrics["fill_ratio"])
                            n_fr = int(metrics["n_frames"])
                            w, h = int(metrics["w"]), int(metrics["h"])
                            reasons: list[str] = []
                            if fill_r < 0.90:
                                reasons.append(f"본체 작음({fill_r * 100:.0f}%)")
                            if w < DISCORD_EMOJI_SIZE or h < DISCORD_EMOJI_SIZE:
                                reasons.append(f"저해상도({w}x{h})")
                            if n_fr >= 50:
                                reasons.append(f"고프레임({n_fr}f)")
                            if not reasons:
                                # Already full-sized & optimal — mark as v3 without re-uploading
                                self.state.mark_optimized(e.id, ANIMATED_OPTIMIZED_VERSION)
                                continue
                            votes = int(item.get("votes", 0))
                            refresh_candidates.append((fill_r, -votes, e, sid, item, ", ".join(reasons)))

                        refresh_candidates.sort(key=lambda t: (t[0], t[1], t[2].name))
                        refresh_batch = refresh_candidates[:refresh_budget]
                        pending_refreshes = max(0, len(refresh_candidates) - len(refresh_batch))

                        for _, _, e, sid, item, reason in refresh_batch:
                            try:
                                # Encode BEFORE deleting so an encoding error never loses the existing emoji
                                img_bytes = await asyncio.to_thread(
                                    load_discord_emoji_bytes,
                                    item,
                                    survey_server_url=self.cfg.survey_server_url,
                                )
                                orig_name = e.name
                                dn = str(item.get("dn") or item.get("n") or orig_name)
                                await e.delete(reason=f"ER Auto-Refresh: 크기 최적화 ({reason})")
                                self.state.record_removed(e.id)
                                await asyncio.sleep(0.6)
                                created = await guild.create_custom_emoji(
                                    name=orig_name,
                                    image=img_bytes,
                                    reason=f"ER Auto-Refresh: 128px v{ANIMATED_OPTIMIZED_VERSION} ({len(img_bytes)/1024:.1f}KB)",
                                )
                                self.state.record_added(
                                    created.id,
                                    survey_id=sid,
                                    slug=created.name,
                                    dn=dn,
                                    animated=True,
                                    optimized_v=ANIMATED_OPTIMIZED_VERSION,
                                )
                                self.state.record_create_event()
                                refreshed_log.append(f"{created} `:{created.name}:` ({reason}, {len(img_bytes)/1024:.1f}KB)")
                                print(
                                    f"[sync] REFRESH :{created.name}: ({reason}, {len(img_bytes)/1024:.1f}KB)"
                                )
                                await asyncio.sleep(1.5)
                            except discord.HTTPException as ex:
                                if ex.status == 429:
                                    errors.append("자동 리프레쉬 중 레이트 리밋(429) — 다음 주기에 자동 재개합니다.")
                                    print("[sync] REFRESH 429 레이트 리밋 도달 — 다음 주기 재개")
                                    break
                                errors.append(f"리프레쉬 실패 :{e.name}: (HTTP {ex.status})")
                                print(f"[sync] REFRESH HTTP 오류 :{e.name}: {ex}")
                            except Exception as ex:
                                errors.append(f"리프레쉬 실패 :{e.name}: ({ex})")
                                print(f"[sync] REFRESH 실패 :{e.name}: {ex}")

                now_str = time.strftime("%Y-%m-%d %H:%M:%S")
                self.state.last_sync_at = now_str
                self.state.last_summary = (
                    f"추가 {len(added_log)} / 삭제 {len(deleted_log)}"
                    + (f" / 최적화 {len(refreshed_log)}" if refreshed_log else "")
                    + (f" / 대기 {deferred_adds}" if deferred_adds else "")
                    + (f" / 오류 {len(errors)}" if errors else "")
                )
                self.state.save()

                if added_log or deleted_log or refreshed_log:
                    lines: list[str] = []
                    if added_log:
                        lines.append(f"**➕ 추가됨 ({len(added_log)}개)**")
                        lines.extend(added_log[:20])
                        if len(added_log) > 20:
                            lines.append(f"... 외 {len(added_log) - 20}개")
                    if refreshed_log:
                        if lines:
                            lines.append("")
                        lines.append(f"**✨ 자동 크기 최적화 교체 ({len(refreshed_log)}개)**")
                        lines.extend(refreshed_log[:20])
                        if len(refreshed_log) > 20:
                            lines.append(f"... 외 {len(refreshed_log) - 20}개")
                    if deleted_log:
                        if lines:
                            lines.append("")
                        lines.append(f"**➖ 삭제됨 ({len(deleted_log)}개)**")
                        lines.extend(deleted_log[:20])
                        if len(deleted_log) > 20:
                            lines.append(f"... 외 {len(deleted_log) - 20}개")
                    if deferred_adds > 0:
                        lines.append(f"\n⏳ 레이트 리밋 보호를 위해 남은 추가 **{deferred_adds}개**는 다음 동기화 주기에 자동 추가됩니다.")
                    if pending_refreshes > 0:
                        lines.append(f"\n🔄 남은 동적 이모지 크기 최적화 **{pending_refreshes}개**는 시간당 한도에 맞춰 자동 교체됩니다.")
                    await self._send_log_embed(
                        guild,
                        f"설문 이모지 자동 동기화 완료 ({triggered_by})",
                        "\n".join(lines),
                        color=0x34D399 if not errors else 0xF59E0B,
                    )

                return {
                    "ok": True,
                    "dry_run": False,
                    "source": source_desc,
                    "plan": plan,
                    "deleted": deleted_log,
                    "added": added_log,
                    "refreshed": refreshed_log,
                    "pending_refreshes": pending_refreshes,
                    "deferred_adds": deferred_adds,
                    "errors": errors,
                }

        @tasks.loop(seconds=60)
        async def auto_sync_loop(self) -> None:
            if not self.cfg.auto_sync_enabled:
                return
            res = await self.execute_sync(dry_run=self.cfg.dry_run, triggered_by="자동 동기화")
            if not res.get("ok") and not res.get("busy"):
                print(f"[sync] 자동 동기화 오류: {res.get('message')}")

    bot = EmojiSyncBot()

    # ---- Slash Commands (Admin / Manage Emojis Only) ----

    @bot.tree.command(name="emoji-status", description="설문 이모지 자동 동기화 상태 및 슬롯 현황 확인")
    @app_commands.default_permissions(manage_emojis_and_stickers=True)
    async def cmd_status(interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        res = await bot.execute_sync(dry_run=True, triggered_by="status")
        if not res.get("ok"):
            await interaction.followup.send(f"상태 조회 실패: {res.get('message')}", ephemeral=True)
            return
        p: SyncPlan = res["plan"]
        emb = discord.Embed(title="설문 이모지 자동 동기화 현황", color=0x38BDF8)
        rem_budget = bot.state.remaining_hourly_create_budget(bot.cfg.hourly_create_limit)
        next_sec = bot.state.next_budget_available_in(bot.cfg.hourly_create_limit)
        budget_txt = f"**{rem_budget}/{bot.cfg.hourly_create_limit}**" + (
            f" (약 {max(1, next_sec // 60)}분 후 회복)" if rem_budget == 0 and next_sec > 0 else ""
        )
        emb.add_field(
            name="동작 설정",
            value=(
                f"자동 동기화: **{'ON' if bot.cfg.auto_sync_enabled else 'OFF'}** ({bot.cfg.sync_interval_sec}초 주기)\n"
                f"자동 크기 최적화: **{'ON' if bot.cfg.auto_refresh_animated else 'OFF'}** (1회 최대 {bot.cfg.max_refreshes_per_sync}개)\n"
                f"시간당 업로드 여유: {budget_txt}\n"
                f"최소 득표수: **{bot.cfg.min_votes}표 이상** · 데이터 소스: `{res['source']}`"
            ),
            inline=False,
        )
        emb.add_field(
            name="정적 이모지 (Static)",
            value=(
                f"봇 관리 중: **{p.static_managed}개** / 한도 **{p.static_quota}개**\n"
                f"기존 수동 보호: {p.static_manual}개\n"
                f"기준 충족({bot.cfg.min_votes}표+): {p.static_eligible}개 → 목표 {p.static_target}개"
            ),
            inline=True,
        )
        emb.add_field(
            name="동적 이모지 (Animated)",
            value=(
                f"봇 관리 중: **{p.animated_managed}개** / 한도 **{p.animated_quota}개**\n"
                f"기존 수동 보호: {p.animated_manual}개\n"
                f"기준 충족({bot.cfg.min_votes}표+): {p.animated_eligible}개 → 목표 {p.animated_target}개"
            ),
            inline=True,
        )
        emb.add_field(
            name="대기 중인 변경사항",
            value=(
                f"추가 예정: **{len(p.to_add)}개** · 삭제(중복 포함) 예정: **{len(p.to_delete)}개**\n"
                f"동적 크기 최적화 대기: **{res.get('pending_refreshes', 0)}개**\n"
                f"수동 삭제 제외됨: **{p.excluded_manual_deletes}개** (`/emoji-readd-deleted`로 복구)"
            ),
            inline=False,
        )
        emb.set_footer(text=f"마지막 동기화: {bot.state.last_sync_at or '없음'} ({bot.state.last_summary})")
        await interaction.followup.send(embed=emb, ephemeral=True)

    @bot.tree.command(name="emoji-sync", description="설문 결과를 디스코드 서버 이모지에 즉시 동기화합니다")
    @app_commands.describe(
        dry_run="True로 설정하면 실제 추가/삭제 없이 예정 목록만 미리 봅니다",
        readd_deleted="True로 설정하면 수동 삭제 제외 목록을 초기화하고 다시 추가합니다",
    )
    @app_commands.default_permissions(manage_emojis_and_stickers=True)
    async def cmd_sync(
        interaction: discord.Interaction,
        dry_run: bool = False,
        readd_deleted: bool = False,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        if readd_deleted and not dry_run:
            cleared = bot.state.clear_manually_deleted()
            if cleared:
                print(f"[sync] /emoji-sync readd_deleted=True 로 수동 삭제 제외 {cleared}건 해제됨")
        res = await bot.execute_sync(dry_run=dry_run, triggered_by=f"수동 ({interaction.user.display_name})")
        if not res.get("ok"):
            await interaction.followup.send(f"동기화 실패: {res.get('message')}", ephemeral=True)
            return

        p: SyncPlan = res["plan"]
        if dry_run:
            lines = [
                f"**[미리보기 Dry-Run]** (기준: {bot.cfg.min_votes}표 이상, 정적 한도 {p.static_quota} / 동적 한도 {p.animated_quota})",
                f"- 추가 예정: **{len(p.to_add)}개**",
                f"- 삭제 예정: **{len(p.to_delete)}개**",
            ]
            if p.to_add:
                lines.append("\n**상위 추가 예정 (최대 15개):**")
                for a in p.to_add[:15]:
                    lines.append(f"• `:{a.slug}:` ({'동적' if a.animated else '정적'}, {a.votes}표) — {a.dn}")
            if p.to_delete:
                lines.append("\n**삭제 예정 (최대 15개):**")
                for d in p.to_delete[:15]:
                    lines.append(f"• `:{d.name}:` ({'동적' if d.animated else '정적'}) — {d.reason}")
            await interaction.followup.send("\n".join(lines)[:1950], ephemeral=True)
            return

        added = res["added"]
        deleted = res["deleted"]
        deferred = res["deferred_adds"]
        errs = res["errors"]
        lines = [
            f"동기화 완료! (추가 **{len(added)}개** · 삭제 **{len(deleted)}개**)",
        ]
        if deferred:
            lines.append(f"⏳ 남은 **{deferred}개**는 레이트 리밋 보호를 위해 다음 주기에 자동 추가됩니다.")
        if errs:
            lines.append("\n⚠️ **경고/오류:**\n" + "\n".join(f"• {x}" for x in errs[:5]))
        await interaction.followup.send("\n".join(lines)[:1950], ephemeral=True)

    @bot.tree.command(name="emoji-pause", description="실시간 자동 이모지 동기화를 일시 정지합니다")
    @app_commands.default_permissions(manage_emojis_and_stickers=True)
    async def cmd_pause(interaction: discord.Interaction) -> None:
        bot.cfg.auto_sync_enabled = False
        bot.cfg.save(bot.config_path)
        await interaction.response.send_message("⏸️ 실시간 자동 이모지 동기화를 일시 정지했습니다. (`/emoji-resume`으로 재개)", ephemeral=True)

    @bot.tree.command(name="emoji-resume", description="일시 정지된 자동 이모지 동기화를 재개합니다")
    @app_commands.default_permissions(manage_emojis_and_stickers=True)
    async def cmd_resume(interaction: discord.Interaction) -> None:
        bot.cfg.auto_sync_enabled = True
        bot.cfg.save(bot.config_path)
        await interaction.response.send_message(
            f"▶️ 실시간 자동 이모지 동기화를 재개했습니다. ({bot.cfg.sync_interval_sec}초 주기)",
            ephemeral=True,
        )

    @bot.tree.command(name="emoji-config", description="최소 득표수, 정적/동적 최대 개수, 동기화 주기를 변경합니다")
    @app_commands.describe(
        min_votes="최소 득표수 기준 (기본 2표)",
        max_static="정적 이모지 최대 개수 (기본 100)",
        max_animated="동적 이모지 최대 개수 (기본 100)",
        interval_sec="자동 동기화 주기 초 (최소 15초, 기본 60초)",
    )
    @app_commands.default_permissions(manage_emojis_and_stickers=True)
    async def cmd_config(
        interaction: discord.Interaction,
        min_votes: Optional[int] = None,
        max_static: Optional[int] = None,
        max_animated: Optional[int] = None,
        interval_sec: Optional[int] = None,
    ) -> None:
        if min_votes is not None:
            bot.cfg.min_votes = max(1, min_votes)
        if max_static is not None:
            bot.cfg.max_static = max(0, min(250, max_static))
        if max_animated is not None:
            bot.cfg.max_animated = max(0, min(250, max_animated))
        if interval_sec is not None:
            bot.cfg.sync_interval_sec = max(15, min(3600, interval_sec))
            bot.auto_sync_loop.change_interval(seconds=bot.cfg.sync_interval_sec)
        bot.cfg.save(bot.config_path)
        await interaction.response.send_message(
            f"설정이 저장되었습니다:\n"
            f"- 최소 득표수: **{bot.cfg.min_votes}표 이상**\n"
            f"- 정적 최대: **{bot.cfg.max_static}개** / 동적 최대: **{bot.cfg.max_animated}개**\n"
            f"- 자동 동기화 주기: **{bot.cfg.sync_interval_sec}초**",
            ephemeral=True,
        )

    @bot.tree.command(name="emoji-top", description="현재 설문조사 실시간 득표 순위 상위 목록을 확인합니다")
    @app_commands.describe(
        emoji_type="조회할 종류 (all / static / animated)",
        limit="표시할 개수 (기본 15, 최대 25)",
    )
    @app_commands.choices(
        emoji_type=[
            app_commands.Choice(name="전체", value="all"),
            app_commands.Choice(name="정적 PNG", value="s"),
            app_commands.Choice(name="동적 GIF", value="a"),
        ]
    )
    async def cmd_top(
        interaction: discord.Interaction,
        emoji_type: str = "all",
        limit: int = 15,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            ranking, _ = await asyncio.to_thread(fetch_live_ranking, bot.cfg)
        except Exception as e:
            await interaction.followup.send(f"순위 조회 실패: {e}", ephemeral=True)
            return
        lim = max(1, min(25, limit))
        filtered = [
            r
            for r in ranking
            if int(r.get("votes", 0)) >= bot.cfg.min_votes
            and (emoji_type == "all" or r.get("t") == emoji_type)
        ]
        if not filtered:
            await interaction.followup.send(f"현재 최소 기준({bot.cfg.min_votes}표 이상)을 충족한 이모지가 없습니다.", ephemeral=True)
            return
        lines = []
        for idx, r in enumerate(filtered[:lim], 1):
            kind = "GIF" if r.get("t") == "a" else "PNG"
            lines.append(f"**#{idx}** `{r.get('votes')}표` [{kind}] **{r.get('dn') or r['id']}** (`:{r.get('slug') or r['id']}:`)")
        emb = discord.Embed(
            title=f"실시간 이모지 득표 TOP {min(lim, len(filtered))} (최소 {bot.cfg.min_votes}표+)",
            description="\n".join(lines)[:4000],
            color=0x34D399,
        )
        await interaction.followup.send(embed=emb, ephemeral=True)

    @bot.tree.command(name="emoji-usage", description="서버 이모티콘 사용 통계를 정적/동적/전체별로 조회합니다 (1회 이상 사용된 이모지만 표시)")
    @app_commands.describe(
        emoji_type="조회할 이모티콘 종류 (둘다 / 정적 / 동적)",
        top_n="상위 몇 위까지 표시할지 (비우면 1회+ 사용 전체, 최대치는 1회+ 사용 이모지 수에 따라 자동 변동)",
        private="True로 설정하면 나에게만 보입니다 (기본: 채널 공개)",
    )
    @app_commands.choices(
        emoji_type=[
            app_commands.Choice(name="둘다 (정적 + 동적)", value="all"),
            app_commands.Choice(name="정적 (PNG)", value="static"),
            app_commands.Choice(name="동적 (GIF)", value="animated"),
        ]
    )
    async def cmd_usage(
        interaction: discord.Interaction,
        emoji_type: str = "all",
        top_n: Optional[app_commands.Range[int, 1, None]] = None,
        private: bool = False,
    ) -> None:
        await interaction.response.defer(ephemeral=private)
        summary = await asyncio.to_thread(bot.usage.get_summary)
        all_used_for_type = await asyncio.to_thread(bot.usage.get_ranking, emoji_type, None)
        max_avail = len(all_used_for_type)

        type_label = {"all": "전체(정적+동적)", "static": "정적(PNG)", "animated": "동적(GIF)"}.get(emoji_type, "전체")
        guild = interaction.guild
        live_map = {str(e.id): e for e in guild.emojis} if guild else {}
        server_total = len(live_map)

        max_info = (
            f"조회 가능 최대 순위: **{max_avail}위** "
            f"(1회+ 사용: 전체 {summary['total_used']}개 · 정적 {summary['static_used']}개 · 동적 {summary['animated_used']}개"
            + (f" / 서버 등록 {server_total}개" if server_total else "")
            + ")"
        )

        if max_avail == 0:
            emb = discord.Embed(
                title=f"서버 이모티콘 사용 통계 — {type_label}",
                description=(
                    f"아직 1회 이상 사용된 **{type_label}** 이모티콘이 없습니다.\n"
                    f"*(0회 미사용 이모지는 순위에서 제외됩니다)*\n\n{max_info}"
                ),
                color=0x94A3B8,
            )
            emb.set_footer(text=f"집계 시작: {summary['tracking_started_at'] or '-'}")
            await interaction.followup.send(embed=emb, ephemeral=private)
            return

        req_top_n = max_avail if top_n is None else max(1, int(top_n))
        shown = all_used_for_type[: min(req_top_n, max_avail)]
        lines: list[str] = []
        for idx, r in enumerate(shown, 1):
            live = live_map.get(r["emoji_id"])
            if live is not None:
                em_str = str(live)
                nm = live.name
            else:
                em_str = "❔"
                nm = r["name"]
            kind = "동적" if r["animated"] else "정적"
            lines.append(
                f"**#{idx}** {em_str} `:{nm}:` — **{r['total_uses']:,}회** "
                f"(채팅 {r['message_uses']:,} · 반응 {r['reaction_uses']:,}) `[{kind}]`"
            )

        note = (
            f"요청: 상위 **{req_top_n}위** → 실제 표시: **1~{len(shown)}위** (현재 1회+ 사용 최대 {max_avail}위)"
            if req_top_n > max_avail
            else f"표시: **1~{len(shown)}위** / 현재 최대 **{max_avail}위** (1회+ 사용 기준)"
        )
        header_line = (
            f"{note}\n"
            f"누적 사용: **{summary['sum_total_uses']:,}회** "
            f"(채팅 {summary['sum_message_uses']:,} · 반응 {summary['sum_reaction_uses']:,}) · "
            f"1회+ 사용: 정적 {summary['static_used']}개 / 동적 {summary['animated_used']}개\n"
        )

        # Split cleanly across embeds (25 lines per embed, <=4 embeds per message)
        page_size = 25
        embeds: list[discord.Embed] = []
        for start in range(0, len(lines), page_size):
            chunk = lines[start : start + page_size]
            end = start + len(chunk)
            desc = (header_line + "\n" if start == 0 else "") + "\n".join(chunk)
            emb = discord.Embed(
                title=(
                    f"서버 이모티콘 사용 통계 TOP {len(shown)} — {type_label}"
                    if start == 0
                    else f"사용 통계 계속 (#{start + 1}~#{end}) — {type_label}"
                ),
                description=desc[:4090],
                color=0x38BDF8,
            )
            if end == len(lines):
                emb.set_footer(
                    text=f"집계 시작: {summary['tracking_started_at'] or '-'} · 0회 미사용 이모지 제외 · /emoji-usage top_n:1~{max_avail}"
                )
            embeds.append(emb)

        for i in range(0, len(embeds), 4):
            await interaction.followup.send(embeds=embeds[i : i + 4], ephemeral=private)

    @cmd_usage.autocomplete("top_n")
    async def cmd_usage_top_n_autocomplete(
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[int]]:
        etype = getattr(interaction.namespace, "emoji_type", None) or "all"
        all_used = await asyncio.to_thread(bot.usage.get_ranking, str(etype), None)
        max_avail = len(all_used)
        if max_avail <= 0:
            return [app_commands.Choice(name="현재 1회+ 사용 이모지 없음 (0개)", value=1)]

        choices: list[app_commands.Choice[int]] = []
        seen: set[int] = set()
        typed = (current or "").strip()
        if typed.isdigit():
            val = max(1, min(max_avail, int(typed)))
            label = (
                f"상위 {val}위 (최대 {max_avail}위 적용)"
                if int(typed) > max_avail
                else f"상위 {val}위 (현재 최대 {max_avail}위)"
            )
            choices.append(app_commands.Choice(name=label, value=val))
            seen.add(val)

        if max_avail not in seen:
            choices.append(app_commands.Choice(name=f"전체 조회 (최대 {max_avail}위)", value=max_avail))
            seen.add(max_avail)

        for preset in (5, 10, 20, 30, 50, 100):
            if preset < max_avail and preset not in seen:
                choices.append(app_commands.Choice(name=f"상위 {preset}위 (최대 {max_avail}위 중)", value=preset))
                seen.add(preset)

        return choices[:25]

    @bot.tree.command(name="emoji-usage-export", description="[관리자 전용] 서버 전체 이모티콘 사용 통계 파일(CSV/JSON)을 다운로드합니다")
    @app_commands.describe(
        file_format="다운로드할 파일 형식 (기본: CSV Excel용)",
        include_unused="True면 0회 미사용 현재 서버 이모지도 파일 하단에 포함 (기본: True)",
    )
    @app_commands.choices(
        file_format=[
            app_commands.Choice(name="CSV (Excel 호환)", value="csv"),
            app_commands.Choice(name="JSON (원본 데이터)", value="json"),
        ]
    )
    @app_commands.default_permissions(administrator=True)
    async def cmd_usage_export(
        interaction: discord.Interaction,
        file_format: str = "csv",
        include_unused: bool = True,
    ) -> None:
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("이 명령어는 서버 **관리자(Administrator)** 권한이 필요합니다.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild or await bot._get_target_guild()
        if guild is None:
            await interaction.followup.send("서버 정보를 불러올 수 없습니다.", ephemeral=True)
            return

        try:
            live_emojis = await guild.fetch_emojis()
        except Exception:
            live_emojis = list(guild.emojis)
        guild_infos = [GuildEmojiInfo(id=e.id, name=e.name, animated=e.animated) for e in live_emojis]

        summary = await asyncio.to_thread(bot.usage.get_summary)
        ts = time.strftime("%Y%m%d_%H%M%S")
        if file_format == "json":
            raw = await asyncio.to_thread(
                bot.usage.export_json_bytes, guild.name, guild_infos, include_unused=include_unused
            )
            fname = f"emoji_usage_stats_{ts}.json"
        else:
            raw = await asyncio.to_thread(
                bot.usage.export_csv_bytes, guild_infos, include_unused=include_unused
            )
            fname = f"emoji_usage_stats_{ts}.csv"

        used_ids = {r["emoji_id"] for r in await asyncio.to_thread(bot.usage.get_ranking, "all", None)}
        unused_cnt = sum(1 for e in guild_infos if str(e.id) not in used_ids)

        dfile = discord.File(io.BytesIO(raw), filename=fname)
        msg = (
            f"📊 **{guild.name} 전체 이모티콘 사용 통계 내보내기 완료**\n"
            f"- 집계 시작: `{summary['tracking_started_at'] or '-'}`\n"
            f"- 누적 사용 횟수: **{summary['sum_total_uses']:,}회** "
            f"(채팅 {summary['sum_message_uses']:,} · 반응 {summary['sum_reaction_uses']:,})\n"
            f"- 1회 이상 사용: **{summary['total_used']}개** "
            f"(정적 {summary['static_used']} · 동적 {summary['animated_used']})\n"
            f"- 현재 서버 0회 미사용: **{unused_cnt}개** "
            f"({'파일에 포함됨' if include_unused else '제외됨'})"
        )
        await interaction.followup.send(content=msg, file=dfile, ephemeral=True)

    @bot.tree.command(
        name="emoji-refresh-animated",
        description="[관리자 전용] 작게 출력되는 기존 동적 이모지를 여백 제거 + 128px 최적화 버전으로 재업로드합니다",
    )
    @app_commands.describe(
        limit="1회 실행당 최대 재업로드 개수 (디스코드 1시간 50개 한도 고려, 기본 20)",
        only_small="True면 투명 여백이 크거나(fill<92%) 96px로 축소됐던 동적 이모지만 선별 교체 (기본 True)",
        dry_run="True면 실제 교체 없이 대상 목록만 미리보기",
    )
    @app_commands.default_permissions(administrator=True)
    async def cmd_refresh_animated(
        interaction: discord.Interaction,
        limit: app_commands.Range[int, 1, 45] = 20,
        only_small: bool = True,
        dry_run: bool = False,
    ) -> None:
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "이 명령어는 서버 **관리자(Administrator)** 권한이 필요합니다.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild or await bot._get_target_guild()
        if guild is None:
            await interaction.followup.send("서버 정보를 불러올 수 없습니다.", ephemeral=True)
            return

        async with bot.sync_lock:
            try:
                live_emojis = await guild.fetch_emojis()
            except Exception:
                live_emojis = list(guild.emojis)

            try:
                ranking, _ = await asyncio.to_thread(fetch_live_ranking, cfg)
            except Exception as e:
                await interaction.followup.send(f"설문 데이터 조회 실패: `{e}`", ephemeral=True)
                return

            item_by_sid = {str(it["id"]): it for it in ranking}
            managed = bot.state.managed
            candidates: list[tuple[float, Any, str, dict[str, Any], str]] = []

            for e in live_emojis:
                if not e.animated:
                    continue
                rec = managed.get(str(e.id))
                if not rec:
                    continue
                if only_small and int(rec.get("optimized_v") or 0) >= 3:
                    continue
                sid = str(rec.get("survey_id") or "")
                item = item_by_sid.get(sid)
                if not item or bool(item.get("custom")):
                    continue
                if only_small:
                    metrics = await asyncio.to_thread(
                        inspect_animated_source_metrics,
                        item,
                        survey_server_url=cfg.survey_server_url,
                    )
                    if not metrics:
                        continue
                    fill_r = float(metrics["fill_ratio"])
                    n_fr = int(metrics["n_frames"])
                    w, h = int(metrics["w"]), int(metrics["h"])
                    reasons: list[str] = []
                    if fill_r < 0.90:
                        reasons.append(f"본체 작음({fill_r * 100:.0f}%)")
                    if w < DISCORD_EMOJI_SIZE or h < DISCORD_EMOJI_SIZE:
                        reasons.append(f"저해상도({w}x{h})")
                    if n_fr >= 50:
                        reasons.append(f"고프레임({n_fr}f)")
                    if not reasons:
                        continue
                    reason_str = ", ".join(reasons)
                else:
                    fill_r = 1.0
                    reason_str = "전체 동적 이모지 재최적화"
                candidates.append((fill_r, e, sid, item, reason_str))

            # Process smallest-character emojis first so the worst ones are fixed in the first batch
            candidates.sort(key=lambda t: (t[0], t[1].name))

            if not candidates:
                await interaction.followup.send(
                    "재최적화가 필요한 봇 관리 동적 이모지가 없습니다.", ephemeral=True
                )
                return

            batch = candidates[: int(limit)]
            remaining = len(candidates) - len(batch)

            if dry_run:
                lines = [
                    f"- `:{e.name}:` — {reason}" for (_, e, _, _, reason) in batch[:25]
                ]
                if len(batch) > 25:
                    lines.append(f"... 외 {len(batch) - 25}개")
                await interaction.followup.send(
                    f"🔍 **동적 이모지 크기 최적화 미리보기** (대상 {len(candidates)}개 중 이번 배치 {len(batch)}개)\n"
                    + "\n".join(lines),
                    ephemeral=True,
                )
                return

            refreshed: list[str] = []
            errors: list[str] = []
            for _, e, sid, item, reason in batch:
                try:
                    img_bytes = await asyncio.to_thread(
                        load_discord_emoji_bytes,
                        item,
                        survey_server_url=cfg.survey_server_url,
                    )
                    orig_name = e.name
                    dn = str(item.get("dn") or item.get("n") or orig_name)
                    await e.delete(reason=f"ER Emoji Bot: 동적 이모지 크기 최적화 교체 ({reason})")
                    bot.state.record_removed(e.id)
                    await asyncio.sleep(0.5)
                    created = await guild.create_custom_emoji(
                        name=orig_name,
                        image=img_bytes,
                        reason=f"ER Emoji Bot: 동적 이모지 128px 최적화 ({len(img_bytes) / 1024:.1f}KB)",
                    )
                    bot.state.record_added(
                        created.id,
                        survey_id=sid,
                        slug=created.name,
                        dn=dn,
                        animated=True,
                        optimized_v=ANIMATED_OPTIMIZED_VERSION,
                    )
                    bot.state.record_create_event()
                    refreshed.append(f"`:{created.name}:` ({len(img_bytes) / 1024:.1f}KB)")
                    await asyncio.sleep(1.1)
                except discord.HTTPException as ex:
                    errors.append(f":{e.name}: HTTP {ex.status} ({ex.text[:80]})")
                    if ex.status == 429:
                        break
                except Exception as ex:
                    errors.append(f":{e.name}: {ex}")

            summary_lines = [
                f"✨ **동적 이모지 크기 최적화 재업로드 완료**",
                f"- 성공: **{len(refreshed)}개** / 이번 배치 {len(batch)}개 (남은 대상: {remaining}개)",
            ]
            if refreshed:
                shown = ", ".join(refreshed[:15])
                if len(refreshed) > 15:
                    shown += f" 외 {len(refreshed) - 15}개"
                summary_lines.append(f"- 교체됨: {shown}")
            if errors:
                summary_lines.append(f"- 오류 ({len(errors)}건): " + "; ".join(errors[:5]))
            if remaining > 0:
                summary_lines.append(
                    "- 디스코드 1시간 50개 생성 제한을 피하기 위해 남은 항목은 잠시 후 `/emoji-refresh-animated`를 다시 실행해 주세요."
                )
            await interaction.followup.send("\n".join(summary_lines), ephemeral=True)

    @bot.tree.command(
        name="emoji-readd-deleted",
        description="[관리자 전용] 서버에서 수동 삭제되어 제외된 설문 이모지를 다시 추가합니다",
    )
    @app_commands.describe(
        dry_run="True면 실제 복구 없이 현재 수동 삭제 제외 목록만 확인합니다",
    )
    @app_commands.default_permissions(manage_emojis_and_stickers=True)
    async def cmd_readd_deleted(
        interaction: discord.Interaction,
        dry_run: bool = False,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild or await bot._get_target_guild()
        if guild is not None:
            try:
                live_emojis = await guild.fetch_emojis()
                bot.state.reconcile({e.id for e in live_emojis}, record_manual_deletes=True)
            except Exception:
                pass

        items = list(bot.state.manually_deleted.values())
        if not items:
            await interaction.followup.send(
                "현재 수동 삭제되어 제외된 이모지가 없습니다.", ephemeral=True
            )
            return

        if dry_run:
            lines = [f"🔍 **수동 삭제 제외 목록 ({len(items)}개)**"]
            for it in items[:25]:
                kind = "동적" if it.get("animated") else "정적"
                lines.append(f"- `:{it.get('slug')}:` ({kind}) — {it.get('dn')} *(감지: {it.get('deleted_at', '-')})*")
            if len(items) > 25:
                lines.append(f"... 외 {len(items) - 25}개")
            lines.append("\n복구하려면 `/emoji-readd-deleted dry_run:False`를 실행해 주세요.")
            await interaction.followup.send("\n".join(lines)[:1950], ephemeral=True)
            return

        cleared = bot.state.clear_manually_deleted()
        res = await bot.execute_sync(
            dry_run=False,
            triggered_by=f"수동 삭제 복구 ({interaction.user.display_name})",
        )
        if not res.get("ok"):
            await interaction.followup.send(
                f"제외 목록 {cleared}개는 해제되었으나 동기화 중 오류가 발생했습니다: {res.get('message')}",
                ephemeral=True,
            )
            return

        added = res.get("added", [])
        deferred = res.get("deferred_adds", 0)
        lines = [
            f"♻️ **수동 삭제 이모지 복구 시작** (제외 해제: **{cleared}개**)",
            f"- 즉시 재추가됨: **{len(added)}개** (128×128 최적화 적용)",
        ]
        if deferred > 0:
            lines.append(f"- ⏳ 남은 **{deferred}개**는 디스코드 시간당 한도에 맞춰 자동 동기화 주기에 순차 재추가됩니다.")
        await interaction.followup.send("\n".join(lines)[:1950], ephemeral=True)

    try:
        bot.run(cfg.bot_token)
    except discord.PrivilegedIntentsRequired:
        print("=" * 68)
        print("[경고] Discord Developer Portal에서 'Message Content Intent'가 꺼져 있어")
        print("       반응(리액션) 이용량 추적 모드로 자동 전환합니다.")
        print("  (채팅 이모지 집계까지 쓰려면 Developer Portal → 봇(Bot) → Message Content Intent ON)")
        print("=" * 68)
        fallback_bot = EmojiSyncBot(enable_message_content=False)
        for cmd in bot.tree.get_commands():
            fallback_bot.tree.add_command(cmd)
        bot = fallback_bot
        try:
            bot.run(cfg.bot_token, log_handler=None)
        except discord.LoginFailure:
            print("[error] 디스코드 봇 토큰이 올바르지 않습니다. discord_bot.json 의 bot_token 을 확인하세요.")
            return 1
        except KeyboardInterrupt:
            print("\n[bot] 봇을 종료합니다.")
    except discord.LoginFailure:
        print("[error] 디스코드 봇 토큰이 올바르지 않습니다. discord_bot.json 의 bot_token 을 확인하세요.")
        return 1
    except KeyboardInterrupt:
        print("\n[bot] 봇을 종료합니다.")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Discord Emoji Auto-Sync Bot for ER Emoji Survey")
    parser.add_argument("--config", default=str(DEFAULT_BOT_CONFIG_PATH), help="Path to discord_bot.json")
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without modifying Discord emojis")
    parser.add_argument(
        "--readd-deleted",
        choices=("no", "ask", "yes"),
        default="no",
        help="On startup, whether to re-add emojis manually deleted from Discord (default: no; use /emoji-readd-deleted in Discord)",
    )
    args = parser.parse_args(argv)
    return _run_bot(Path(args.config), cli_dry_run=args.dry_run, readd_deleted_mode=args.readd_deleted)


if __name__ == "__main__":
    raise SystemExit(main())
