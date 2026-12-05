"""Emoji catalog deduplication, rich metadata normalization, and strict naming validation."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Optional

# Verified visual/code duplicate IDs -> canonical kept ID
DUPLICATE_CANONICAL_MAP: dict[str, str] = {
    "Emotion_Spine_1.38_Lenox_2020009": "Emotion_Rare_Lenox_2020009",
    "Emotion_Spine_1.41_Mai_2045007": "Emotion_Rare_Mai_2045007",
    "Emotion_Spine_1.38_Vanya_2064005": "Emotion_Rare_Vanya_2064005",
    "Emotion_Spine_1.38_Charlotte_2073012": "Emotion_Rare_Charlotte_2073012",
    "Emotion_SeasonPass_Common_2073009": "Emotion_Common_Charlotte_2073009",
}

GRADE_KO: dict[str, str] = {
    "Legendary": "전설",
    "Rare": "희귀",
    "Common": "일반",
    "Custom": "커스텀",
    "Unknown": "일반",
}

# Explicit fallback for 4-digit character codes used in SeasonPass / 7-digit IDs
FALLBACK_CHAR_CODE_MAP: dict[str, tuple[str, str]] = {
    "2001": ("Jackie", "재키"),
    "2003": ("Fiora", "피오라"),
    "2019": ("Emma", "엠마"),
    "2024": ("Adela", "아델라"),
    "2033": ("Nicky", "니키"),
    "2036": ("Eva", "이바"),
    "2067": ("Abigail", "아비게일"),
    "2072": ("Katja", "카티야"),
    "2073": ("Charlotte", "샬럿"),
}

SLUG_RE = re.compile(r"^[a-z0-9_]{2,32}$")
DISPLAY_NAME_RE = re.compile(r"^[0-9A-Za-z가-힣ㄱ-ㅎㅏ-ㅣ\s._\-&!?()]+$")


def extract_ko_name(ck: str, fallback: str = "") -> str:
    """Extract clean Korean name from labels like '샬럿 (Charlotte)' -> '샬럿'."""
    s = (ck or "").strip()
    if not s:
        return fallback
    m = re.match(r"^(.+?)\s*\([^)]+\)\s*$", s)
    return m.group(1).strip() if m else s


def _sanitize_slug(raw: str, max_len: int = 32) -> str:
    s = re.sub(r"[^a-zA-Z0-9_]+", "_", raw.strip().lower())
    s = re.sub(r"_+", "_", s).strip("_")
    if len(s) < 2:
        s = f"er_{s or 'emoji'}"
    if len(s) > max_len:
        s = s[:max_len].rstrip("_")
    return s


def _ensure_unique_slug(base_slug: str, item_type: str, grade: str, used_slugs: set[str]) -> str:
    cand = _sanitize_slug(base_slug)
    if cand not in used_slugs:
        used_slugs.add(cand)
        return cand

    # Prefer descriptive disambiguation suffix (_rare / _leg / _gif / _2 ...)
    suffixes: list[str] = []
    if item_type == "a" and grade == "Rare":
        suffixes.extend(["_gif", "_rare"])
    elif item_type == "a" and grade == "Legendary":
        suffixes.extend(["_gif", "_leg"])
    elif item_type == "a":
        suffixes.append("_gif")
    else:
        if grade == "Rare":
            suffixes.append("_rare")
        elif grade == "Legendary":
            suffixes.append("_leg")
        suffixes.append("_png")
    for idx in range(2, 100):
        suffixes.append(f"_{idx}")

    for suf in suffixes:
        trimmed = cand[: 32 - len(suf)].rstrip("_")
        trial = f"{trimmed}{suf}"
        if trial not in used_slugs and SLUG_RE.match(trial):
            used_slugs.add(trial)
            return trial

    raise RuntimeError(f"Could not allocate unique slug for {base_slug}")


def build_char_code_map(items: list[dict[str, Any]]) -> dict[str, tuple[str, str]]:
    """Build 4-digit character code -> (English key, Korean name) map from catalog."""
    counts: dict[str, Counter[tuple[str, str]]] = defaultdict(Counter)
    for it in items:
        if it.get("m") == "character":
            m = re.search(r"_(2\d{3})\d{3}$", it["id"])
            if m:
                counts[m.group(1)][(it["c"], extract_ko_name(it.get("ck", ""), it["c"]))] += 1

    out = dict(FALLBACK_CHAR_CODE_MAP)
    for code, counter in counts.items():
        if counter:
            out[code] = counter.most_common(1)[0][0]
    return out


def normalize_emoji_item(
    it: dict[str, Any],
    char_code_map: dict[str, tuple[str, str]],
    used_slugs: set[str],
) -> dict[str, Any]:
    """Enrich an emoji catalog dict with structured character, acquisition source, display name, and unique Discord slug."""
    eid: str = it["id"]
    cat: str = it.get("c", "")
    ck: str = it.get("ck", "")
    macro: str = it.get("m", "misc")
    grade: str = it.get("g", "Common")
    itype: str = it.get("t", "s")
    grade_ko = GRADE_KO.get(grade, "일반")

    ch = "공용"
    src = "기타"
    dn = it.get("n", eid)
    base_slug = eid

    # 1. Character emojis
    if macro == "character":
        char_ko = extract_ko_name(ck, cat)
        ch = char_ko
        # Detect special skin prefix like AdmiralLeon
        skin_label = ""
        m_adm = re.match(r"^Emotion_(?:Common|Rare|Legendary)_Admiral([A-Za-z]+)_(\d+)$", eid)
        if m_adm:
            skin_label = f"제독 {char_ko}"
            ch = skin_label
            num_raw = m_adm.group(2)
            seq = int(num_raw[-3:]) if len(num_raw) >= 3 else int(num_raw)
            src = "캐릭터 스킨 · 상점"
            dn = f"{skin_label} #{seq:02d}"
            base_slug = f"er_admiral_{cat}_{seq:02d}"
        else:
            m_num = re.search(r"_(\d+)$", eid)
            num_raw = m_num.group(1) if m_num else "0"
            if len(num_raw) == 7:
                seq = int(num_raw[-3:])
                src = "캐릭터 · 상점" if itype == "s" else "캐릭터 · 애니메이션"
                dn = f"{char_ko} #{seq:02d}"
                base_slug = f"er_{cat}_{seq:02d}"
            else:
                seq = int(num_raw) if num_raw.isdigit() else 0
                src = "캐릭터 · 기본/초기" if itype == "s" else "캐릭터 · 초기 애니메이션"
                dn = f"{char_ko} 초기 #{seq:02d}"
                base_slug = f"er_{cat}_old{seq:02d}"

    # 2. SeasonPass / KEL
    elif cat == "SeasonPass":
        m_kel = re.match(r"^Emotion_\w+_S(\d+)_(\d{4})KEL_(\d+)$", eid)
        m_sp_char = re.match(r"^Emotion_SeasonPass_Common_(2\d{3})(\d{3})$", eid)
        m_sp_misc = re.match(r"^Emotion_SeasonPass_Common_(\d+)$", eid)
        if m_kel:
            season, year, num = m_kel.group(1), m_kel.group(2), m_kel.group(3)
            ch = f"S{season} {year} KEL"
            src = f"시즌{season} · {year} KEL 팩"
            dn = f"S{season} KEL #{num}"
            base_slug = f"er_s{season}_kel_{num}"
        elif m_sp_char:
            ccode, seq_s = m_sp_char.group(1), m_sp_char.group(2)
            eng, ko = char_code_map.get(ccode, ("SeasonPass", "공용"))
            seq = int(seq_s)
            ch = ko
            src = "시즌 패스 보상"
            dn = f"{ko} · 시즌 패스 #{seq:02d}"
            base_slug = f"er_sp_{eng}_{seq:02d}"
        elif m_sp_misc:
            seq = int(m_sp_misc.group(1))
            ch = "공용"
            src = "시즌 패스 보상"
            dn = f"시즌 패스 #{seq:02d}"
            base_slug = f"er_sp_{seq:02d}"
        else:
            src = "시즌 패스"
            dn = f"시즌 패스 · {it.get('n', eid)}"
            base_slug = f"er_sp_{it.get('n', eid)}"

    # 3. ERPASS
    elif cat == "ERPASS":
        m = re.search(r"ERPASS_(\d+)$", eid)
        num = m.group(1) if m else it.get("n", eid)
        ch = "ER 패스"
        src = f"ER 패스 ({grade_ko})"
        dn = f"ER 패스 #{num}"
        base_slug = f"er_pass_{num}"

    # 4. Collabs (GGST / P5R)
    elif cat == "Collab_GGST":
        m = re.search(r"S(\d+)_GGST_(\d+)$", eid)
        season, num = (m.group(1), m.group(2)) if m else ("9", it.get("n", eid))
        ch = "길티기어 콜라보"
        src = f"시즌{season} 길티기어 스트라이브 콜라보"
        dn = f"길티기어 #{num}"
        base_slug = f"er_ggst_{num}"

    elif cat == "Collab_P5R":
        m = re.search(r"S(\d+)_P5R_(\d+)$", eid)
        season, num = (m.group(1), m.group(2)) if m else ("10", it.get("n", eid))
        ch = "페르소나5 콜라보"
        src = f"시즌{season} 페르소나5 로열 콜라보"
        dn = f"페르소나5 #{num}"
        base_slug = f"er_p5r_{num}"

    # 5. ERCon Pack
    elif cat == "ERCon":
        m = re.search(r"(\d+)(?:st|nd|rd|th)_ERCon_Pack_(\d+)$", eid, flags=re.I)
        if m:
            ver, num = m.group(1), m.group(2)
            ch = f"ER콘 {ver}탄"
            src = f"ER콘 {ver}탄 스페셜 팩"
            dn = f"ER콘 {ver}탄 #{num}"
            base_slug = f"er_ercon{ver}_{num}"
        else:
            ch = "ER콘"
            src = "ER콘 팩"
            dn = f"ER콘 · {it.get('n', eid)}"
            base_slug = f"er_ercon_{it.get('n', eid)}"

    # 6. Esports Team Packs
    elif cat == "Esports":
        m = re.search(r"S(\d+)_EsportsPack_(\d+)$", eid)
        if m:
            season, num = m.group(1), m.group(2)
            ch = f"S{season} 이스포츠"
            src = f"시즌{season} 이스포츠 팀 팩"
            dn = f"S{season} 이스포츠 #{num}"
            base_slug = f"er_s{season}_esp_{num}"
        else:
            ch = "이스포츠"
            src = "이스포츠 팀 팩"
            dn = f"이스포츠 · {it.get('n', eid)}"
            base_slug = f"er_esp_{it.get('n', eid)}"

    # 7. Special Packs
    elif cat == "Special":
        if "Halloween2022_" in eid:
            num = eid.rsplit("_", 1)[-1]
            ch = "할로윈 2022"
            src = "할로윈 2022 스페셜 팩"
            dn = f"할로윈 2022 #{num}"
            base_slug = f"er_hw22_{num}"
        elif "Kiosk_Pack_" in eid:
            num = eid.rsplit("_", 1)[-1]
            ch = "키오스크 팩"
            src = "키오스크 스페셜 팩"
            dn = f"키오스크 팩 #{num}"
            base_slug = f"er_kiosk_{num}"
        elif "Tactic_Pack_" in eid:
            num = eid.rsplit("_", 1)[-1]
            ch = "전술 팩"
            src = "전술(Tactic) 스페셜 팩"
            dn = f"전술 팩 #{num}"
            base_slug = f"er_tactic_{num}"
        elif "Muchi_Pack_" in eid:
            num = eid.rsplit("_", 1)[-1]
            ch = "무치 팩"
            src = "무치(Muchi) 스페셜 팩"
            dn = f"무치 팩 #{num}"
            base_slug = f"er_muchi_{num}"
        else:
            ch = "스페셜 팩"
            src = "스페셜 팩"
            dn = f"스페셜 #{it.get('n', eid)}"
            base_slug = f"er_spec_{it.get('n', eid)}"

    # 8. Event
    elif cat == "Event":
        m = re.search(r"Event_(\d+)$", eid)
        num = m.group(1) if m else it.get("n", eid)
        ch = "이벤트"
        src = "이벤트 보상 (애니메이션)" if itype == "a" else "이벤트 보상"
        dn = f"이벤트 #{num}"
        base_slug = f"er_event_{num}"

    # 9. Rank Reward
    elif cat == "RankReward":
        num = eid.rsplit("_", 1)[-1]
        ch = "랭크 보상"
        src = "시즌 랭크 티어 보상"
        dn = f"랭크 보상 #{num}"
        base_slug = f"er_rank_{num}"

    # 10. Creator / Partner
    elif cat == "Creator":
        m_named = re.match(r"^Emotion_([A-Za-z]+)_(\d+)$", eid)
        if m_named and m_named.group(1) not in ("Common", "Rare", "Legendary"):
            cname, num = m_named.group(1), m_named.group(2)
            ch = f"크리에이터 {cname}"
            src = f"크리에이터 파트너 ({cname})"
            dn = f"{cname} #{num}"
            base_slug = f"er_cr_{cname}_{num}"
        else:
            num = eid.rsplit("_", 1)[-1]
            ch = "크리에이터"
            src = "크리에이터 파트너 보상"
            dn = f"크리에이터 #{num}"
            base_slug = f"er_cr_{num}"

    # 11. Starter
    elif cat == "Starter":
        num = eid.rsplit("_", 1)[-1]
        ch = "스타터"
        src = "기본 지급 · 스타터"
        dn = f"스타터 #{num}"
        base_slug = f"er_st_{num}"

    # 12. CommonMisc
    elif cat == "CommonMisc":
        num = eid.rsplit("_", 1)[-1]
        ch = "공용"
        src = "기본 공용 (애니메이션)" if itype == "a" else "기본 공용"
        dn = f"공용 #{num}"
        base_slug = f"er_common_{num}"

    else:
        ch = extract_ko_name(ck, cat or "기타")
        src = ck or cat or "기타"
        dn = f"{ch} · {it.get('n', eid)}"
        base_slug = f"er_{cat}_{it.get('n', eid)}"

    slug = _ensure_unique_slug(base_slug, itype, grade, used_slugs)

    enriched = dict(it)
    enriched["ch"] = ch
    enriched["src"] = src
    enriched["dn"] = dn
    enriched["slug"] = slug
    enriched["n"] = dn
    return enriched


def parse_custom_tags(raw_tags: str) -> list[str]:
    """Parse comma/hashtag/whitespace separated tags into a clean deduplicated list (max 10 tags)."""
    if not raw_tags:
        return []
    # Split on comma, semicolon, newline, or hashtag
    parts = re.split(r"[,;\n#]+", raw_tags)
    out: list[str] = []
    seen: set[str] = set()
    for p in parts:
        # Also split multi-word chunks only if separated by multiple spaces; keep single spaces inside short phrases?
        # Users often type "#따봉 #웃음" or "따봉, 웃음" or "따봉 웃음"
        for tok in re.split(r"\s+", p.strip()):
            t = re.sub(r"[^0-9A-Za-z가-힣ㄱ-ㅎㅏ-ㅣ_\-]", "", tok).strip("_-")
            if len(t) < 1 or len(t) > 16:
                continue
            low = t.lower()
            if low not in seen:
                seen.add(low)
                out.append(t)
                if len(out) >= 10:
                    return out
    return out


def _detect_character_from_text(
    texts: list[str],
    character_catalog: Optional[list[tuple[str, str]]] = None,
) -> Optional[tuple[str, str]]:
    """Auto-detect an Eternal Return character (eng, ko) mentioned in name, tags, or filename."""
    if not character_catalog:
        return None
    joined = " ".join(t for t in texts if t).strip()
    if not joined:
        return None
    joined_low = joined.lower()
    # Sort longer names first to avoid partial match collisions (e.g. '리 다이린' vs '리')
    candidates = sorted(character_catalog, key=lambda x: max(len(x[0]), len(x[1])), reverse=True)
    for eng, ko in candidates:
        if ko and len(ko) >= 2 and ko in joined:
            return (eng, ko)
        if eng and len(eng) >= 3 and re.search(rf"(?<![a-z0-9]){re.escape(eng.lower())}(?![a-z0-9])", joined_low):
            return (eng, ko)
    return None


def validate_custom_emoji_fields(
    display_name: str,
    raw_slug: str,
    character_name: str,
    existing_slugs: set[str],
    *,
    tags_raw: str = "",
    filename: str = "",
    character_catalog: Optional[list[tuple[str, str]]] = None,
) -> dict[str, Any]:
    """Validate and normalize naming/tag fields for a user-uploaded custom emoji (name, slug, char, tags are all optional)."""
    tags = parse_custom_tags(tags_raw)

    # 1. Clean optional display name (fallback to filename stem or auto number)
    dn = re.sub(r"\s+", " ", (display_name or "").strip())
    if dn:
        if len(dn) < 1 or len(dn) > 24:
            raise ValueError("이모지 이름은 1~24자로 입력해주세요.")
        if not DISPLAY_NAME_RE.match(dn):
            raise ValueError("이모지 이름에는 한글, 영문, 숫자, 공백 및 기본 기호(._-&!?())만 사용할 수 있습니다.")
    else:
        stem = Path(filename).stem if filename else ""
        stem = re.sub(r"[^0-9A-Za-z가-힣ㄱ-ㅎㅏ-ㅣ\s._\-&!?()]+", " ", stem)
        stem = re.sub(r"[\s_]+", " ", stem).strip()[:24]
        if len(stem) >= 2:
            dn = stem
        else:
            next_idx = sum(1 for s in existing_slugs if s.startswith("custom_")) + 1
            dn = f"커스텀 #{next_idx:02d}"

    # 2. Character / subject (manual choice or auto-detected from name / tags / filename)
    ch = re.sub(r"\s+", " ", (character_name or "").strip())[:20]
    detected_eng = ""
    if ch and ch != "공용":
        if not DISPLAY_NAME_RE.match(ch):
            raise ValueError("캐릭터/대상 이름에 허용되지 않는 문자가 포함되어 있습니다.")
        # Look up English key if known
        if character_catalog:
            for eng, ko in character_catalog:
                if ko == ch or eng.lower() == ch.lower():
                    detected_eng = eng.lower()
                    break
    else:
        hit = _detect_character_from_text([dn, " ".join(tags), Path(filename).stem if filename else ""], character_catalog)
        if hit:
            detected_eng, ch = hit[0].lower(), hit[1]
        else:
            ch = "공용"

    # Auto-add detected character to tags if not already present (helps tag filtering/search)
    if ch != "공용" and not any(t.lower() == ch.lower() for t in tags):
        tags = [ch] + tags[:9]

    # 3. Optional Discord shortcode (validate if provided, auto-generate if omitted)
    slug_in = (raw_slug or "").strip().lower()
    if slug_in:
        if re.search(r"[^a-z0-9_\-\s]", slug_in):
            raise ValueError("디스코드 코드명은 영문 소문자(a-z), 숫자(0-9), 언더스코어(_)만 사용할 수 있습니다.")
        slug_clean = re.sub(r"[\s\-]+", "_", slug_in)
        slug_clean = re.sub(r"_+", "_", slug_clean).strip("_")
        if len(slug_clean) < 2:
            raise ValueError("디스코드 코드명은 최소 2자 이상이어야 합니다.")
        if not slug_clean.startswith("custom_"):
            slug_clean = f"custom_{slug_clean}"
        if len(slug_clean) > 32:
            raise ValueError("디스코드 코드명은 접두사(custom_) 포함 최대 32자까지 가능합니다. (입력 가능 최대 25자)")
        if not SLUG_RE.match(slug_clean):
            raise ValueError("유효하지 않은 디스코드 코드명 형식입니다. (2~32자 영문 소문자/숫자/_)")
        if slug_clean in existing_slugs:
            raise ValueError(f"이미 사용 중인 디스코드 코드명입니다: :{slug_clean}: (다른 코드명을 입력하거나 비워두면 자동 생성됩니다.)")
    else:
        ascii_parts: list[str] = []
        if detected_eng:
            ascii_parts.append(re.sub(r"[^a-z0-9]+", "", detected_eng))
        stem_ascii = re.sub(r"[^a-z0-9_]+", "_", (Path(filename).stem if filename else "").lower()).strip("_")
        dn_ascii = re.sub(r"[^a-z0-9_]+", "_", dn.lower()).strip("_")
        tag_ascii = re.sub(r"[^a-z0-9_]+", "_", " ".join(tags).lower()).strip("_")
        for cand_part in (dn_ascii, tag_ascii, stem_ascii):
            if cand_part and len(cand_part) >= 2 and cand_part not in ascii_parts:
                ascii_parts.append(cand_part[:16])
                break
        if not ascii_parts:
            ascii_parts.append("emoji")
        base_core = re.sub(r"_+", "_", "_".join(ascii_parts)).strip("_")[:20]
        base_slug = f"custom_{base_core}"
        if base_slug not in existing_slugs and SLUG_RE.match(base_slug):
            slug_clean = base_slug
        else:
            slug_clean = ""
            for n in range(1, 10000):
                suf = f"_{n:02d}"
                trial = f"{base_slug[:32 - len(suf)].rstrip('_')}{suf}"
                if trial not in existing_slugs and SLUG_RE.match(trial):
                    slug_clean = trial
                    break
            if not slug_clean:
                raise ValueError("자동 코드명 생성에 실패했습니다. 디스코드 코드명을 직접 입력해주세요.")

    full_dn = dn if (ch == "공용" or dn.startswith(ch)) else f"{ch} · {dn}"
    tag_preview = " ".join(f"#{t}" for t in tags[:3])
    source_label = f"커스텀 · {tag_preview}" if tag_preview else "커스텀 업로드"

    return {
        "display_name": dn,
        "full_display_name": full_dn,
        "character_name": ch,
        "slug": slug_clean,
        "tags": tags,
        "tags_csv": ",".join(tags),
        "source_label": source_label,
    }


def migrate_db_duplicates(db_path: Path, dup_map: dict[str, str], canonical_types: dict[str, str]) -> dict[str, int]:
    """Merge duplicate emoji votes in SQLite DB into their canonical IDs and refresh submission counts."""
    if not db_path.exists():
        return {"migrated_votes": 0, "updated_submissions": 0}

    migrated = 0
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys=ON;")
        for old_id, new_id in dup_map.items():
            rows = conn.execute(
                "SELECT submission_id FROM votes WHERE emoji_id = ?", (old_id,)
            ).fetchall()
            if not rows:
                continue
            new_type = canonical_types.get(new_id, "s")
            for r in rows:
                conn.execute(
                    "INSERT OR IGNORE INTO votes (submission_id, emoji_id, emoji_type) VALUES (?, ?, ?)",
                    (r["submission_id"], new_id, new_type),
                )
            cur = conn.execute("DELETE FROM votes WHERE emoji_id = ?", (old_id,))
            migrated += cur.rowcount

        # Recalculate counts for every submission
        subs = conn.execute("SELECT id FROM submissions").fetchall()
        updated_subs = 0
        for s in subs:
            sid = int(s["id"])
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
            updated_subs += 1

        conn.commit()
        return {"migrated_votes": migrated, "updated_submissions": updated_subs}
    finally:
        conn.close()


def deduplicate_and_normalize_catalog(
    survey_dir: Path,
    db_path: Path,
    remove_duplicate_files: bool = True,
) -> dict[str, Any]:
    """Deduplicate survey/data/emojis.json, normalize all emoji metadata/slugs, and migrate survey.db."""
    emojis_json_path = survey_dir / "data" / "emojis.json"
    raw = json.loads(emojis_json_path.read_text(encoding="utf-8"))
    orig_items: list[dict[str, Any]] = raw.get("items", [])

    # 1. Remove verified duplicates & track removed asset paths
    kept_items: list[dict[str, Any]] = []
    removed_items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for it in orig_items:
        eid = it["id"]
        if eid in DUPLICATE_CANONICAL_MAP or eid in seen_ids:
            removed_items.append(it)
            continue
        seen_ids.add(eid)
        kept_items.append(it)

    # 2. Build character code map & normalize every kept item
    # Allocate base slugs to static/Common items first so animated/Rare duplicates get clean _gif/_rare suffixes
    char_code_map = build_char_code_map(kept_items)
    used_slugs: set[str] = set()
    order_indices = sorted(
        range(len(kept_items)),
        key=lambda i: (
            0 if kept_items[i].get("t") == "s" else 1,
            0 if kept_items[i].get("g") == "Common" else 1,
            kept_items[i]["id"],
        ),
    )
    normalized_by_idx: dict[int, dict[str, Any]] = {}
    for idx in order_indices:
        normalized_by_idx[idx] = normalize_emoji_item(kept_items[idx], char_code_map, used_slugs)
    normalized_items = [normalized_by_idx[i] for i in range(len(kept_items))]

    # 3. Recompute category counts accurately
    cat_counts = Counter(it["c"] for it in normalized_items)
    new_categories = []
    for cat in raw.get("categories", []):
        cnt = cat_counts.get(cat["key"], 0)
        if cnt > 0:
            c2 = dict(cat)
            c2["count"] = cnt
            new_categories.append(c2)

    raw["items"] = normalized_items
    raw["categories"] = new_categories
    raw["dedup_removed"] = sorted(DUPLICATE_CANONICAL_MAP.keys())
    raw["naming_schema_version"] = 2

    emojis_json_path.write_text(
        json.dumps(raw, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )

    # 4. Optionally clean up duplicate asset files
    removed_files: list[str] = []
    if remove_duplicate_files:
        for it in removed_items:
            for key in ("p", "th"):
                rel = it.get(key)
                if not rel:
                    continue
                fp = survey_dir / rel
                if fp.exists() and fp.is_file():
                    fp.unlink()
                    removed_files.append(rel)

    # 5. Migrate existing DB votes
    canonical_types = {it["id"]: it.get("t", "s") for it in normalized_items}
    db_res = migrate_db_duplicates(db_path, DUPLICATE_CANONICAL_MAP, canonical_types)

    return {
        "original_count": len(orig_items),
        "kept_count": len(normalized_items),
        "removed_ids": [it["id"] for it in removed_items],
        "removed_files": removed_files,
        "unique_slugs": len(used_slugs),
        "db_migration": db_res,
    }


if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent
    summary = deduplicate_and_normalize_catalog(
        survey_dir=root / "survey",
        db_path=root / "data" / "survey.db",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
