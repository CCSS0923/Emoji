"""Build a lightweight, static web emoji survey picker integrated with Google Forms."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import time
from collections import Counter
from pathlib import Path
from typing import Any, Optional

from PIL import Image


PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_DIR = PROJECT_ROOT / "src" / "survey_template"

# Eternal Return character English -> Korean display name mapping
CHAR_KO: dict[str, str] = {
    "Abigail": "아비게일",
    "Adela": "아델라",
    "Adina": "아디나",
    "AdmiralLeon": "레온",
    "Adriana": "아드리아나",
    "Aiden": "에이든",
    "Alex": "알렉스",
    "Alonso": "알론소",
    "Arda": "아르다",
    "Aya": "아야",
    "Barbara": "바바라",
    "Bernice": "버니스",
    "Bianca": "비앙카",
    "Bihyung": "비형",
    "Blair": "블레어",
    "Camilo": "카밀로",
    "Cathy": "캐시",
    "Celine": "셀린",
    "Charlotte": "샬럿",
    "Chiara": "키아라",
    "Chloe": "클로에",
    "Coraline": "코랄린",
    "Craver": "크레이버",
    "Daniel": "다니엘",
    "Darko": "다르코",
    "DebiMarlene": "데비&마를렌",
    "Echion": "에키온",
    "Elena": "엘레나",
    "Eleven": "일레븐",
    "Emma": "엠마",
    "Estelle": "에스텔",
    "Eva": "이바",
    "Felix": "펠릭스",
    "Fenrir": "펜리르",
    "Fiora": "피오라",
    "Garnet": "가넷",
    "Hana": "하나",
    "Hart": "하트",
    "Haze": "헤이즈",
    "Henry": "헨리",
    "Hisui": "히스이",
    "Hyejin": "혜진",
    "Hyunwoo": "현우",
    "Irem": "이렘",
    "Isaac": "아이작",
    "Isol": "아이솔",
    "Istvan": "이슈트반",
    "Jackie": "재키",
    "Jan": "얀",
    "Jenny": "제니",
    "Johann": "요한",
    "Justyna": "유스티나",
    "Karla": "칼라",
    "Katja": "카티야",
    "Kenneth": "케네스",
    "Laura": "라우라",
    "Leni": "레니",
    "Lenore": "르노어",
    "Lenox": "레녹스",
    "Leon": "레온",
    "LiDailin": "리 다이린",
    "Lucia": "루시아",
    "Luke": "루크",
    "Lyanh": "이안",
    "Magnus": "매그너스",
    "Mai": "마이",
    "Markus": "마커스",
    "Martina": "마르티나",
    "Meissa": "메이사",
    "Mirka": "미르카",
    "Nadine": "나딘",
    "Nadja": "나쟈",
    "Nathapon": "나타폰",
    "Niah": "니아",
    "Nicky": "니키",
    "Piolo": "피올로",
    "Priya": "프리야",
    "Rio": "리오",
    "Rozzi": "로지",
    "Seres": "세레스",
    "Shoichi": "쇼이치",
    "Silvia": "실비아",
    "Sissela": "시셀라",
    "Sua": "수아",
    "Tazia": "타지아",
    "Theodore": "테오도르",
    "Tia": "띠아",
    "Tsubame": "츠바메",
    "Vanya": "바냐",
    "William": "윌리엄",
    "Xiukai": "쇼우",
    "Xuelin": "슈린",
    "YuMin": "유민",
    "Yuki": "유키",
    "Zahir": "자히르",
}

CHAR_LOOKUP_LOWER = {k.lower(): (k if k != "AdmiralLeon" else "Leon", v) for k, v in CHAR_KO.items()}


def _classify_emoji(eid: str) -> tuple[str, str, str, str, str]:
    """Return (category_key, category_label_ko, group['character'|'other'], macro_key, short_name)."""
    # Strip standard prefixes
    rest = re.sub(r"^Emotion_(?:Common|Rare|Legendary|Spine)_", "", eid, flags=re.I)
    rest = re.sub(r"^Emotion_", "", rest, flags=re.I)
    # Handle Emotion_Spine_1.38_Charlotte_2073012
    rest = re.sub(r"^\d+\.\d+_", "", rest)

    parts = rest.split("_")
    tok = parts[0] if parts else rest
    low = tok.lower()
    low_full = eid.lower()

    if low in CHAR_LOOKUP_LOWER:
        canon_en, ko = CHAR_LOOKUP_LOWER[low]
        short = "_".join(parts[1:]) if len(parts) > 1 else rest
        return (canon_en, f"{ko} ({canon_en})", "character", "character", short or eid)

    # Collab & Esports sub-groups
    if "_p5r_" in low_full:
        return ("Collab_P5R", "페르소나 5 로열 콜라보 (P5R)", "other", "collab", rest)
    if "_ggst_" in low_full:
        return ("Collab_GGST", "길티기어 스트라이브 콜라보 (GGST)", "other", "collab", rest)
    if "esportspack" in low_full or (re.match(r"^s\d+$", low) and "pack" in low_full):
        return ("Esports", "이스포츠 팀 팩 (Esports)", "other", "season", rest)

    # Non-character categories
    if low == "erpass":
        return ("ERPASS", "ER 패스 (ERPASS)", "other", "erpass", rest)
    if low == "event":
        return ("Event", "이벤트 (Event)", "other", "event", rest)
    if low in ("1st", "2nd", "3rd"):
        return ("ERCon", "ER콘 팩 (ERCon)", "other", "collab", rest)
    if low in ("kiosk", "tactic", "muchi", "halloween2022"):
        return ("Special", "스페셜 팩", "other", "collab", rest)
    if re.match(r"^s\d+$", low) or low == "seasonpass":
        return ("SeasonPass", "시즌 패스 / 시즌 팩", "other", "season", rest)

    # Creator / Streamer (St_6xxx, Gwork, Haqueen, Onecricle, Saten)
    nums = re.findall(r"\d+", eid)
    last_num = int(nums[-1]) if nums else 0
    if 6000 <= last_num < 7000 or low in ("gwork", "haqueen", "onecricle", "saten"):
        return ("Creator", "크리에이터 / 파트너", "other", "misc", rest)
    if low == "st":
        return ("Starter", "기본 / 스타터 (St)", "other", "misc", rest)
    if 5000 <= last_num < 6000:
        return ("RankReward", "랭크 / 시즌 보상", "other", "season", rest)
    if tok.isdigit():
        return ("CommonMisc", "기본 / 공용", "other", "misc", rest)

    return ("Etc", "기타", "other", "misc", rest)


def _compute_recency_scores(items: list[dict[str, Any]], build_num: int, history_path: Path) -> dict[str, float]:
    """Compute a 0..10000+ recency score per emoji from ER ID series + patch first-seen history."""
    # Load/update first-seen build history so newly patched emojis always rank at the very top
    history: dict[str, int] = {}
    if history_path.exists():
        try:
            history = json.loads(history_path.read_text(encoding="utf-8"))
        except Exception:
            history = {}

    baseline_build = min(history.values()) if history else build_num
    changed = False
    for it in items:
        eid = it["id"]
        if eid not in history:
            history[eid] = build_num
            changed = True
    if changed and build_num > 0:
        history_path.parent.mkdir(parents=True, exist_ok=True)
        history_path.write_text(json.dumps(history, indent=2, ensure_ascii=False), encoding="utf-8")

    # Dynamic series maxima so future patches auto-scale cleanly
    def _last_num(eid: str) -> int:
        nums = re.findall(r"\d+", eid)
        return int(nums[-1]) if nums else 0

    max_erpass = max((_last_num(it["id"]) for it in items if 4000 <= _last_num(it["id"]) < 5000), default=4194)
    max_event = max((_last_num(it["id"]) for it in items if 3000 <= _last_num(it["id"]) < 4000), default=3203)
    max_rank = max((_last_num(it["id"]) for it in items if 5000 <= _last_num(it["id"]) < 6000), default=5058)
    max_creator = max((_last_num(it["id"]) for it in items if 6000 <= _last_num(it["id"]) < 7000), default=6080)
    max_pack = max((_last_num(it["id"]) for it in items if 2000 <= _last_num(it["id"]) < 3000), default=2045)
    max_collab = max((_last_num(it["id"]) for it in items if 8000 <= _last_num(it["id"]) < 9000), default=8016)
    max_char = max(
        (int(m.group(1)) for it in items if (m := re.search(r"_20(\d{2})(\d{3})$", it["id"]))),
        default=92,
    )
    max_season = max(
        (int(m.group(1)) for it in items if (m := re.search(r"_S(\d+)_", it["id"], re.I))),
        default=12,
    )

    scores: dict[str, float] = {}
    for it in items:
        eid = it["id"]
        etype = it.get("type", "")
        is_spine = etype == "animated_spine"
        last_num = _last_num(eid)

        # Future-patch boost: emojis first seen in newer builds than baseline jump to top
        seen_build = history.get(eid, baseline_build)
        patch_boost = max(0, seen_build - baseline_build) * 1000.0

        mc = re.search(r"_20(\d{2})(\d{3})$", eid)
        if mc:
            ch = int(mc.group(1))
            seq = int(mc.group(2))
            base = 1500.0 + (ch / max(1, max_char)) * 8000.0
            if ch < max_char - 10 and seq >= 6:
                base = max(base, 4500.0 + min(seq, 20) * 240.0)
            if is_spine:
                base = max(base, 7200.0 + (ch / max(1, max_char)) * 2600.0)
            score = base + seq * 0.5
        elif 4000 <= last_num < 5000:
            score = 1800.0 + ((last_num - 4000) / max(1, max_erpass - 4000)) * 8000.0
        elif 3000 <= last_num < 4000:
            score = 1800.0 + ((last_num - 3000) / max(1, max_event - 3000)) * 8000.0
        elif 5000 <= last_num < 6000:
            score = 2000.0 + ((last_num - 5000) / max(1, max_rank - 5000)) * 7800.0
        elif 6000 <= last_num < 7000:
            score = 2200.0 + ((last_num - 6000) / max(1, max_creator - 6000)) * 7200.0
        elif 8000 <= last_num < 9000:
            score = 7200.0 + ((last_num - 8000) / max(1, max_collab - 8000)) * 2100.0
        elif (ms := re.search(r"_S(\d+)_", eid, re.I)) is not None:
            snum = int(ms.group(1))
            score = 2000.0 + ((snum - 1) / max(1, max_season)) * 7600.0 + (last_num % 100) * 0.5
        elif 2000 <= last_num < 3000:
            score = 2500.0 + ((last_num - 2000) / max(1, max_pack - 2000)) * 7100.0
        else:
            score = 100.0 + min(last_num, 150) * 10.0

        scores[eid] = round(score + patch_boost, 2)

    return scores


def _needs_update(src: Path, dst: Path) -> bool:
    if not dst.exists():
        return True
    s_stat = src.stat()
    d_stat = dst.stat()
    return s_stat.st_mtime > d_stat.st_mtime + 0.5


def _convert_gif_to_webp(src_gif: Path, dst_webp: Path, target_size: int, quality: int) -> None:
    frames: list[Image.Image] = []
    durations: list[int] = []
    with Image.open(src_gif) as im:
        n = getattr(im, "n_frames", 1)
        for i in range(n):
            im.seek(i)
            fr = im.convert("RGBA")
            if target_size > 0 and (fr.width != target_size or fr.height != target_size):
                fr = fr.resize((target_size, target_size), Image.Resampling.LANCZOS)
            frames.append(fr)
            durations.append(max(20, int(im.info.get("duration", 40) or 40)))

    dst_webp.parent.mkdir(parents=True, exist_ok=True)
    if len(frames) == 1:
        frames[0].save(dst_webp, format="WEBP", quality=quality, method=4)
    else:
        frames[0].save(
            dst_webp,
            format="WEBP",
            save_all=True,
            append_images=frames[1:],
            duration=durations,
            loop=0,
            quality=quality,
            method=4,
            minimize_size=True,
        )


def build_sprite_sheets(
    survey_dir: Path,
    *,
    tile_size: int = 96,
    cols: int = 10,
    rows: int = 10,
    quality: int = 80,
) -> dict[str, Any]:
    """Pack all built-in emoji thumbnails into 10x10 WebP sprite sheets ordered by newest rank.

    Updates survey/data/emojis.json in-place with top-level `sprites` metadata and per-item
    `sp: [sheet_idx, col, row]` coordinates.
    """
    emojis_path = survey_dir / "data" / "emojis.json"
    if not emojis_path.exists():
        return {"sheets": 0, "packed": 0, "total_bytes": 0}

    data = json.loads(emojis_path.read_text(encoding="utf-8"))
    items: list[dict[str, Any]] = data.get("items", [])
    sprites_dir = survey_dir / "assets" / "sprites"
    sprites_dir.mkdir(parents=True, exist_ok=True)

    # Order newest-first so the initial viewport loads from sprite_00.webp in 1 HTTP request
    ordered_indices = sorted(
        range(len(items)),
        key=lambda i: (-float(items[i].get("r", 0.0)), str(items[i].get("id", ""))),
    )

    per_sheet = cols * rows
    sheet_w = tile_size * cols
    sheet_h = tile_size * rows
    sheet_rel_paths: list[str] = []
    packed = 0
    total_bytes = 0

    valid_entries: list[tuple[int, Path]] = []
    for idx in ordered_indices:
        it = items[idx]
        rel = it.get("th") or it.get("p") or ""
        if not rel:
            it.pop("sp", None)
            continue
        fp = survey_dir / rel
        if fp.exists() and fp.is_file():
            valid_entries.append((idx, fp))
        else:
            it.pop("sp", None)

    num_sheets = (len(valid_entries) + per_sheet - 1) // per_sheet
    for s_idx in range(num_sheets):
        chunk = valid_entries[s_idx * per_sheet : (s_idx + 1) * per_sheet]
        canvas = Image.new("RGBA", (sheet_w, sheet_h), (0, 0, 0, 0))
        for pos, (item_idx, fp) in enumerate(chunk):
            col = pos % cols
            row = pos // cols
            try:
                with Image.open(fp) as im:
                    rgba = im.convert("RGBA")
                    w, h = rgba.size
                    if w != tile_size or h != tile_size:
                        scale = min(tile_size / max(1, w), tile_size / max(1, h))
                        nw = max(1, int(round(w * scale)))
                        nh = max(1, int(round(h * scale)))
                        rgba = rgba.resize((nw, nh), Image.Resampling.LANCZOS)
                        ox = col * tile_size + (tile_size - nw) // 2
                        oy = row * tile_size + (tile_size - nh) // 2
                    else:
                        ox = col * tile_size
                        oy = row * tile_size
                    canvas.paste(rgba, (ox, oy), rgba)
                    items[item_idx]["sp"] = [s_idx, col, row]
                    packed += 1
            except Exception:
                items[item_idx].pop("sp", None)

        rel_sheet = f"assets/sprites/sprite_{s_idx:02d}.webp"
        out_fp = survey_dir / rel_sheet
        canvas.save(out_fp, format="WEBP", quality=quality, method=4)
        total_bytes += out_fp.stat().st_size
        sheet_rel_paths.append(rel_sheet)

    # Remove any obsolete extra sprite sheets from earlier builds
    valid_names = {Path(p).name for p in sheet_rel_paths}
    for old_fp in sprites_dir.glob("sprite_*.webp"):
        if old_fp.name not in valid_names:
            try:
                old_fp.unlink()
            except OSError:
                pass

    data["sprites"] = {
        "size": tile_size,
        "cols": cols,
        "rows": rows,
        "sheets": sheet_rel_paths,
    }
    emojis_path.write_text(
        json.dumps(data, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    return {"sheets": len(sheet_rel_paths), "packed": packed, "total_bytes": total_bytes}


def ensure_sprite_sheets(survey_dir: Path) -> None:
    """Build missing WebP sprite sheets on-the-fly if emojis.json references sheets not yet on disk."""
    emojis_path = survey_dir / "data" / "emojis.json"
    if not emojis_path.exists():
        return
    try:
        data = json.loads(emojis_path.read_text(encoding="utf-8"))
    except Exception:
        return
    sp = data.get("sprites")
    if isinstance(sp, dict) and sp.get("sheets"):
        if all((survey_dir / rel).exists() for rel in sp["sheets"]):
            return
    print("[survey] 썸네일 스프라이트 시트 자동 생성 중 (최초 1회)...")
    t0 = time.time()
    res = build_sprite_sheets(survey_dir)
    print(
        f"[survey] 스프라이트 시트 {res['sheets']}장 생성 완료 "
        f"({res['packed']}개, {res['total_bytes'] / (1024 * 1024):.2f} MB, {time.time() - t0:.1f}s)"
    )


def main(argv: Optional[list[str]] = None) -> int:
    t0 = time.time()
    parser = argparse.ArgumentParser(
        description="Build static Google-Form-connected web emoji survey from extracted output/."
    )
    parser.add_argument("--input", default="output", help="Extractor output directory (default: output)")
    parser.add_argument("--out", default="survey", help="Survey web directory to generate (default: survey)")
    parser.add_argument(
        "--anim-format",
        choices=["webp", "gif"],
        default="webp",
        help="Animated image format for web survey (default: webp, ~4x smaller than gif)",
    )
    parser.add_argument(
        "--anim-size",
        type=int,
        default=128,
        help="Animated preview size in px for webp conversion (default: 128)",
    )
    parser.add_argument("--webp-quality", type=int, default=78, help="Animated WebP quality 1-100 (default: 78)")
    parser.add_argument("--force", action="store_true", help="Force re-copy/re-convert all assets")
    parser.add_argument("--reset-config", action="store_true", help="Overwrite survey/config.js with default template")
    args = parser.parse_args(argv)

    in_dir = Path(args.input)
    if not in_dir.is_absolute():
        in_dir = PROJECT_ROOT / in_dir
    out_dir = Path(args.out)
    if not out_dir.is_absolute():
        out_dir = PROJECT_ROOT / out_dir

    manifest_path = in_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(
            f"manifest.json not found at {manifest_path}. Run run.bat first to extract emojis."
        )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    items = manifest.get("items", [])
    try:
        build_num = int(manifest.get("client", {}).get("build_num", 0) or 0)
    except ValueError:
        build_num = 0
    recency_scores = _compute_recency_scores(
        items,
        build_num=build_num,
        history_path=PROJECT_ROOT / "data" / "emoji_history.json",
    )
    print(f"[survey] Loaded {len(items)} items from {manifest_path} (ER v{manifest.get('client', {}).get('version', '?')})")

    static_out = out_dir / "assets" / "static"
    anim_out = out_dir / "assets" / "animated"
    thumbs_out = out_dir / "assets" / "thumbs"
    data_out = out_dir / "data"
    for d in (static_out, anim_out, thumbs_out, data_out):
        d.mkdir(parents=True, exist_ok=True)

    # Copy static template files (preserving user's config.js unless --reset-config)
    for fname in ("index.html", "admin.html", "style.css", "app.js"):
        shutil.copy2(TEMPLATE_DIR / fname, out_dir / fname)

    cfg_dest = out_dir / "config.js"
    if args.reset_config or not cfg_dest.exists():
        shutil.copy2(TEMPLATE_DIR / "config.default.js", cfg_dest)
        print(f"[survey] Created default config: {cfg_dest}")
    else:
        print(f"[survey] Preserved existing user config: {cfg_dest}")

    # Prepare copy & conversion tasks
    survey_items: list[dict[str, Any]] = []
    cat_counts: Counter[tuple[str, str, str]] = Counter()
    anim_jobs: list[tuple[Path, Path]] = []

    copied_static = 0
    copied_thumbs = 0

    for it in items:
        eid = it["id"]
        is_anim = bool(it.get("gif"))
        cat_key, cat_label, cat_group, macro_key, short_name = _classify_emoji(eid)
        grade = it.get("grade", "Unknown")

        if not is_anim:
            src_png = in_dir / it["png"]
            if not src_png.exists():
                continue
            dst_png = static_out / f"{eid}.png"
            if args.force or _needs_update(src_png, dst_png):
                shutil.copy2(src_png, dst_png)
                copied_static += 1
            survey_items.append(
                {
                    "id": eid,
                    "n": short_name,
                    "t": "s",
                    "g": grade,
                    "c": cat_key,
                    "ck": cat_label,
                    "m": macro_key,
                    "r": recency_scores.get(eid, 0),
                    "p": f"assets/static/{eid}.png",
                }
            )
            cat_counts[(cat_key, cat_label, cat_group)] += 1
        else:
            src_gif = in_dir / it["gif"]
            if not src_gif.exists():
                continue

            # Copy static thumbnail for fast initial poster display
            thumb_rel = ""
            if it.get("png"):
                src_th = in_dir / it["png"]
                if src_th.exists():
                    dst_th = thumbs_out / f"{eid}.png"
                    if args.force or _needs_update(src_th, dst_th):
                        shutil.copy2(src_th, dst_th)
                        copied_thumbs += 1
                    thumb_rel = f"assets/thumbs/{eid}.png"

            if args.anim_format == "webp":
                dst_anim = anim_out / f"{eid}.webp"
                rel_anim = f"assets/animated/{eid}.webp"
            else:
                dst_anim = anim_out / f"{eid}.gif"
                rel_anim = f"assets/animated/{eid}.gif"

            if args.force or _needs_update(src_gif, dst_anim):
                anim_jobs.append((src_gif, dst_anim))

            survey_items.append(
                {
                    "id": eid,
                    "n": short_name,
                    "t": "a",
                    "g": grade,
                    "c": cat_key,
                    "ck": cat_label,
                    "m": macro_key,
                    "r": recency_scores.get(eid, 0),
                    "p": rel_anim,
                    "th": thumb_rel,
                }
            )
            cat_counts[(cat_key, cat_label, cat_group)] += 1

    print(f"[survey] Static PNGs updated: {copied_static} | Thumbnails updated: {copied_thumbs}")

    if anim_jobs:
        print(
            f"[survey] Preparing {len(anim_jobs)} animated previews "
            f"(format={args.anim_format}, size={args.anim_size}px)..."
        )
        max_workers = min(8, max(2, os.cpu_count() or 4))

        def work(pair: tuple[Path, Path]) -> None:
            src_g, dst_a = pair
            if args.anim_format == "webp":
                _convert_gif_to_webp(src_g, dst_a, args.anim_size, args.webp_quality)
            else:
                shutil.copy2(src_g, dst_a)

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            list(pool.map(work, anim_jobs))

    # Sort items nicely: animated first within each view? No, sort by category label (Korean) then type (animated first) then id
    survey_items.sort(key=lambda x: (0 if x["t"] == "a" else 1, x["ck"], x["id"]))

    categories = [
        {"key": k, "label": lbl, "group": grp, "count": cnt}
        for (k, lbl, grp), cnt in sorted(cat_counts.items(), key=lambda kv: (kv[0][2] != "other", kv[0][1]))
    ]

    emojis_json = {
        "client": manifest.get("client", {}),
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "anim_format": args.anim_format,
        "categories": categories,
        "items": survey_items,
    }
    (data_out / "emojis.json").write_text(
        json.dumps(emojis_json, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )

    # Apply v2 deduplication & normalized naming/Discord slugs
    from .emoji_naming import deduplicate_and_normalize_catalog

    naming_res = deduplicate_and_normalize_catalog(
        survey_dir=out_dir,
        db_path=PROJECT_ROOT / "data" / "survey.db",
        remove_duplicate_files=True,
    )
    final_count = naming_res["kept_count"]

    # Build fast WebP thumbnail sprite sheets (100 emojis per HTTP request)
    sprite_res = build_sprite_sheets(out_dir)
    print(
        f"[survey] Sprite sheets : {sprite_res['sheets']} WebP sheets "
        f"({sprite_res['packed']} thumbnails, {sprite_res['total_bytes'] / (1024 * 1024):.2f} MB)"
    )

    # Calculate final deploy size
    total_bytes = sum(p.stat().st_size for p in out_dir.rglob("*") if p.is_file())
    elapsed = time.time() - t0
    print("=" * 64)
    print(f"[survey] Built web survey in {elapsed:.1f}s!")
    print(f"  Output folder : {out_dir}")
    print(f"  Total emojis  : {final_count} (dedup removed={len(naming_res['removed_ids'])}, unique slugs={naming_res['unique_slugs']})")
    print(f"  Deploy size   : {total_bytes / (1024 * 1024):.1f} MB")
    print(f"  Config file   : {out_dir / 'config.js'}")
    print(f"  Launch server : start_survey.bat")
    print("=" * 64)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
