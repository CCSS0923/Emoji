"""Main CLI entrypoint for Eternal Return in-game emoji extraction."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Optional

import numpy as np
import UnityPy
from PIL import Image

from .gif_encoder import encode_transparent_gif
from .locator import discover_emotion_bundles, inspect_client
from .spine_extractor import build_spine_job
from .sprite_extractor import AssetResolver
from .unity_anim import build_unity_anim_job


PROJECT_ROOT = Path(__file__).resolve().parent.parent
RENDERER_SERVER = PROJECT_ROOT / "renderer" / "server.mjs"
CACHE_FILE = PROJECT_ROOT / ".cache" / "bundle_index.json"


def _infer_grade(name: str) -> str:
    low = name.lower()
    if "legendary" in low:
        return "Legendary"
    if "rare" in low:
        return "Rare"
    if "common" in low:
        return "Common"
    return "Unknown"


def _safe_filename(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*]', "_", name).strip()


def _walk_components(go_obj: Any, resolver: AssetResolver) -> list[tuple[Any, str, Any]]:
    """Return list of (go, component_type_or_script_name, component_obj) for the prefab tree."""
    out: list[tuple[Any, str, Any]] = []

    def rec(g_obj: Any) -> None:
        go = g_obj.read()
        rt = None
        for c in go.m_Component:
            c_obj = resolver.resolve_pptr_obj(c.component) or c.component
            tname = c_obj.type.name
            if tname in ("Transform", "RectTransform"):
                rt = c_obj.read()
                out.append((go, tname, c_obj))
            elif tname == "MonoBehaviour":
                sn = resolver.get_script_name(c_obj)
                out.append((go, f"MB:{sn}" if sn else "MonoBehaviour", c_obj))
            else:
                out.append((go, tname, c_obj))
        if rt is not None:
            for ch in rt.m_Children:
                ch_rt = resolver.resolve_pptr_obj(ch)
                if ch_rt is not None:
                    ch_go = resolver.resolve_pptr_obj(ch_rt.read().m_GameObject)
                    if ch_go is not None:
                        rec(ch_go)

    rec(go_obj)
    return out


def _pick_best_frame_index(frames: list[Image.Image]) -> int:
    """Pick the frame with the largest opaque area (avoids blank fade-in frame 0)."""
    if len(frames) <= 1:
        return 0
    best_idx = len(frames) // 2
    best_score = -1
    step = max(1, len(frames) // 12)
    candidates = sorted(set(list(range(0, len(frames), step)) + [len(frames) // 2]))
    for idx in candidates:
        try:
            alpha = frames[idx].getchannel("A")
            hist = alpha.histogram()
            score = sum(hist[128:])
            if score > best_score:
                best_score = score
                best_idx = idx
        except Exception:
            continue
    return best_idx


def _find_node_exe() -> str:
    node = shutil.which("node")
    if node:
        return node
    for cand in [
        r"C:\Program Files\nodejs\node.exe",
        r"C:\Program Files (x86)\nodejs\node.exe",
    ]:
        if os.path.exists(cand):
            return cand
    raise RuntimeError("Node.js not found on PATH. Please install Node.js 18+.")


def _load_config(config_path: Path) -> dict[str, Any]:
    defaults = {
        "game_dir": "",
        "output_dir": "output",
        "fps": 25,
        "animated_size": 256,
        "extract_extra_atlas": True,
        "keep_frames": False,
        "alpha_threshold": 96,
    }
    if config_path.exists():
        try:
            user_cfg = json.loads(config_path.read_text(encoding="utf-8"))
            defaults.update({k: v for k, v in user_cfg.items() if v is not None})
        except Exception as e:
            print(f"[warn] Could not parse {config_path}: {e}")
    return defaults


def main(argv: Optional[list[str]] = None) -> int:
    t_start = time.time()
    cfg = _load_config(PROJECT_ROOT / "config.json")

    parser = argparse.ArgumentParser(
        description="Extract static (PNG) and animated (GIF + PNG) in-game emojis from Eternal Return."
    )
    parser.add_argument("--game-dir", default=cfg["game_dir"] or None, help="Eternal Return install directory")
    parser.add_argument("--output", default=cfg["output_dir"], help="Output directory (default: output)")
    parser.add_argument("--fps", type=int, default=int(cfg["fps"]), help="Animated GIF FPS (default: 25)")
    parser.add_argument("--size", type=int, default=int(cfg["animated_size"]), help="Animated output size in px (default: 256)")
    parser.add_argument("--alpha-threshold", type=int, default=int(cfg["alpha_threshold"]), help="GIF alpha cutoff 0-255 (default: 96)")
    parser.add_argument(
        "--only",
        choices=["all", "static", "animated", "spine", "unity"],
        default="all",
        help="Extract only a subset of emotion types",
    )
    parser.add_argument("--filter", default="", help="Only process prefabs whose name contains this substring")
    parser.add_argument("--keep-frames", action="store_true", default=bool(cfg["keep_frames"]), help="Keep individual PNG frames for animated emojis")
    parser.add_argument("--no-extra-atlas", action="store_true", help="Skip standalone unreferenced sprites in Emotion.spriteatlasv2")
    parser.add_argument("--force", action="store_true", help="Force full re-extraction even if client version is unchanged")
    parser.add_argument("--rescan", action="store_true", help="Force rescanning Addressables bundles")
    args = parser.parse_args(argv)

    out_root = Path(args.output)
    if not out_root.is_absolute():
        out_root = PROJECT_ROOT / out_root
    static_dir = out_root / "static"
    anim_gif_dir = out_root / "animated" / "gif"
    anim_png_dir = out_root / "animated" / "png"
    anim_frames_dir = out_root / "animated" / "frames"
    extra_atlas_dir = out_root / "extra_atlas"
    manifest_path = out_root / "manifest.json"

    # 1. Locate Eternal Return client
    client = inspect_client(args.game_dir)
    print(f"[client] Eternal Return v{client.version} (build {client.build_num}, rev {client.rev[:10]})")
    print(f"[client] Path: {client.game_dir}")

    # Check if already extracted for this exact client build
    if (
        not args.force
        and not args.filter
        and args.only == "all"
        and manifest_path.exists()
    ):
        try:
            prev = json.loads(manifest_path.read_text(encoding="utf-8"))
            prev_c = prev.get("client", {})
            prev_opts = prev.get("options", {})
            if (
                prev_c.get("version") == client.version
                and prev_c.get("build_num") == client.build_num
                and prev_c.get("rev") == client.rev
                and prev_c.get("catalog_hash") == client.catalog_hash
                and prev_opts.get("fps") == args.fps
                and prev_opts.get("size") == args.size
                and prev_opts.get("alpha_threshold") == args.alpha_threshold
                and prev.get("summary", {}).get("failed_count", 0) == 0
            ):
                print(
                    f"[skip] Output is already up-to-date for v{client.version} (build {client.build_num}). "
                    "Pass --force to re-extract."
                )
                return 0
        except Exception:
            pass

    # 2. Discover Emotion prefab bundle + dependencies
    plan = discover_emotion_bundles(client, cache_path=CACHE_FILE, force_rescan=args.rescan)
    print(f"[load] Loading {len(plan.all_bundles)} bundles into UnityPy...")
    env = UnityPy.load(*plan.all_bundles)
    resolver = AssetResolver(env)

    # Index all sprites in Emotion.spriteatlasv2 by name (case-insensitive) for official thumbnails & extra atlas
    emotion_atlas_sprites: dict[str, Any] = {}
    emotion_atlas_by_lower: dict[str, Any] = {}
    for o in env.objects:
        if o.type.name == "SpriteAtlas":
            sa = o.read()
            if sa.m_Name == "Emotion":
                for p in sa.m_PackedSprites:
                    sp_obj = resolver.resolve_pptr_obj(p)
                    if sp_obj is not None:
                        sname = sp_obj.read().m_Name
                        emotion_atlas_sprites[sname] = sp_obj
                        emotion_atlas_by_lower[sname.lower()] = sp_obj
                break
    print(f"[atlas] Indexed {len(emotion_atlas_sprites)} sprites in Emotion.spriteatlasv2")

    # 3. Classify all Emotion prefabs
    prefab_entries: list[tuple[str, Any]] = []
    seen_prefabs: set[str] = set()
    for cpath, obj in sorted(env.container.items(), key=lambda kv: kv[0]):
        low_path = cpath.lower()
        if not low_path.startswith("assets/addressables/prefab/emotion/"):
            continue
        if not low_path.endswith(".prefab"):
            continue
        if low_path in seen_prefabs:
            continue
        seen_prefabs.add(low_path)
        pname = Path(cpath).stem
        if args.filter and args.filter.lower() not in pname.lower():
            continue
        prefab_entries.append((pname, obj))

    print(f"[scan] Found {len(prefab_entries)} Emotion prefabs")

    static_dir.mkdir(parents=True, exist_ok=True)
    anim_gif_dir.mkdir(parents=True, exist_ok=True)
    anim_png_dir.mkdir(parents=True, exist_ok=True)

    used_atlas_sprite_names: set[str] = set()
    manifest_items: dict[str, dict[str, Any]] = {}
    animated_jobs: list[dict[str, Any]] = []
    skipped_empty: list[dict[str, Any]] = []
    failed_items: list[dict[str, Any]] = []

    work_dir = Path(tempfile.mkdtemp(prefix="er-emoji-work-"))
    try:
        work_sprites_dir = work_dir / "sprites"
        work_spine_dir = work_dir / "spine"
        exported_unity_sprites: dict[tuple[str, int], str] = {}
        exported_spine_files: dict[tuple[str, int], str] = {}

        static_count = 0
        spine_queued = 0
        unity_queued = 0

        for pname, obj in prefab_entries:
            safe_name = _safe_filename(pname)
            comps = _walk_components(obj, resolver)
            comp_types = {t for _, t, _ in comps}

            is_spine = "MB:SkeletonGraphic" in comp_types
            is_animator = "Animator" in comp_types

            if is_spine:
                if args.only not in ("all", "animated", "spine"):
                    continue
                try:
                    job = build_spine_job(
                        prefab_name=safe_name,
                        root_go_obj=obj,
                        resolver=resolver,
                        spine_export_dir=work_spine_dir,
                        exported_files=exported_spine_files,
                        fps=args.fps,
                    )
                    if job is None:
                        raise RuntimeError("Failed to extract SkeletonGraphic data")
                    animated_jobs.append(job)
                    spine_queued += 1
                    manifest_items[safe_name] = {
                        "id": safe_name,
                        "prefab": pname,
                        "type": "animated_spine",
                        "grade": _infer_grade(pname),
                        "png": f"animated/png/{safe_name}.png",
                        "gif": f"animated/gif/{safe_name}.gif",
                    }
                except Exception as e:
                    failed_items.append({"id": safe_name, "type": "animated_spine", "error": str(e)})

            elif is_animator:
                if args.only not in ("all", "animated", "unity"):
                    continue
                try:
                    job = build_unity_anim_job(
                        prefab_name=safe_name,
                        root_go_obj=obj,
                        resolver=resolver,
                        sprite_export_dir=work_sprites_dir,
                        exported_sprites=exported_unity_sprites,
                        fps=args.fps,
                    )
                    if job is None:
                        raise RuntimeError("Failed to extract Animator/AnimationClip data")
                    animated_jobs.append(job)
                    unity_queued += 1
                    manifest_items[safe_name] = {
                        "id": safe_name,
                        "prefab": pname,
                        "type": "animated_unity",
                        "grade": _infer_grade(pname),
                        "png": f"animated/png/{safe_name}.png",
                        "gif": f"animated/gif/{safe_name}.gif",
                    }
                    # Mark all sprites referenced by this prefab/clip as used
                    for _, ct, cobj in comps:
                        if ct == "MB:Image":
                            tt = cobj.read_typetree()
                            sp_obj = resolver.resolve_pptr_dict(cobj.assets_file, tt.get("m_Sprite"))
                            if sp_obj is not None:
                                used_atlas_sprite_names.add(sp_obj.read().m_Name)
                except Exception as e:
                    failed_items.append({"id": safe_name, "type": "animated_unity", "error": str(e)})

            else:
                if args.only not in ("all", "static"):
                    continue
                # Static emotion: find its UI.Image sprite
                img_objs = [cobj for _, ct, cobj in comps if ct == "MB:Image"]
                extracted = False
                has_assigned_sprite = False
                for img_obj in img_objs:
                    tt = img_obj.read_typetree()
                    sp_pptr = tt.get("m_Sprite") or {}
                    if int(sp_pptr.get("m_PathID", 0)) != 0:
                        has_assigned_sprite = True
                    sp_obj = resolver.resolve_pptr_dict(img_obj.assets_file, sp_pptr)
                    if sp_obj is not None:
                        sp_name = sp_obj.read().m_Name
                        used_atlas_sprite_names.add(sp_name)
                        pil_img = resolver.get_sprite_image(sp_obj, restore_rect=True)
                        out_png = static_dir / f"{safe_name}.png"
                        pil_img.save(out_png, format="PNG")
                        static_count += 1
                        manifest_items[safe_name] = {
                            "id": safe_name,
                            "prefab": pname,
                            "type": "static",
                            "grade": _infer_grade(pname),
                            "sprite": sp_name,
                            "width": pil_img.width,
                            "height": pil_img.height,
                            "png": f"static/{safe_name}.png",
                            "gif": None,
                        }
                        extracted = True
                        break
                if not extracted:
                    if not has_assigned_sprite:
                        skipped_empty.append(
                            {
                                "id": safe_name,
                                "type": "static",
                                "reason": "Empty placeholder prefab in client (m_Sprite unassigned)",
                            }
                        )
                    else:
                        failed_items.append(
                            {
                                "id": safe_name,
                                "type": "static",
                                "error": "Assigned m_Sprite could not be resolved",
                            }
                        )

        print(
            f"[extract] Static PNGs written: {static_count} | "
            f"Animated queued: {spine_queued} Spine + {unity_queued} Unity = {len(animated_jobs)}"
        )

        # 4. Run headless browser renderer for all animated jobs (Spine 4.2 + Unity UI)
        render_results_by_name: dict[str, dict[str, Any]] = {}
        if animated_jobs:
            jobs_file = work_dir / "jobs.json"
            jobs_file.write_text(
                json.dumps({"outputSize": args.size, "jobs": animated_jobs}, ensure_ascii=False),
                encoding="utf-8",
            )
            node_exe = _find_node_exe()
            if not (PROJECT_ROOT / "renderer" / "node_modules" / "@esotericsoftware" / "spine-webgl").exists():
                raise RuntimeError(
                    "Spine WebGL renderer dependencies are not installed. "
                    "Run 'npm install' inside renderer/ or use run.bat."
                )

            print(f"[render] Launching headless renderer for {len(animated_jobs)} animated emotions...")
            proc = subprocess.run(
                [node_exe, str(RENDERER_SERVER), "--work-dir", str(work_dir)],
                cwd=str(PROJECT_ROOT / "renderer"),
            )
            results_file = work_dir / "render_results.json"
            if results_file.exists():
                rdata = json.loads(results_file.read_text(encoding="utf-8"))
                for item in rdata.get("results", []):
                    render_results_by_name[item["name"]] = item
            if proc.returncode != 0 and not render_results_by_name:
                raise RuntimeError(f"Headless renderer failed with exit code {proc.returncode}")

            # 5. Encode rendered PNG frames into clean transparent GIFs + representative PNGs
            print(f"[gif] Encoding {len(animated_jobs)} transparent GIFs (fps={args.fps}, alpha_threshold={args.alpha_threshold})...")

            def process_animated_job(job: dict[str, Any]) -> tuple[str, Optional[dict[str, Any]], Optional[str]]:
                name = job["name"]
                rinfo = render_results_by_name.get(name)
                if not rinfo or rinfo.get("status") != "ok":
                    err = (rinfo or {}).get("error", "Renderer produced no result")
                    return (name, None, err)

                raw_file = work_dir / "raw" / f"{name}.rgba"
                frames: list[Image.Image] = []
                if raw_file.exists():
                    rw = int(rinfo.get("width", args.size))
                    rh = int(rinfo.get("height", args.size))
                    fc = int(rinfo.get("frameCount", 0))
                    arr = np.fromfile(raw_file, dtype=np.uint8)
                    expected = fc * rw * rh * 4
                    if fc <= 0 or arr.size != expected:
                        return (name, None, f"Raw RGBA size mismatch: got {arr.size}, expected {expected}")
                    arr = arr.reshape((fc, rh, rw, 4))
                    frames = [Image.fromarray(arr[i], mode="RGBA") for i in range(fc)]
                    try:
                        raw_file.unlink()
                    except OSError:
                        pass
                else:
                    fdir = work_dir / "frames" / name
                    frame_paths = sorted(fdir.glob("frame_*.png"))
                    if not frame_paths:
                        return (name, None, "No rendered frames found")
                    for fp in frame_paths:
                        with Image.open(fp) as im:
                            frames.append(im.convert("RGBA"))

                gif_path = anim_gif_dir / f"{name}.gif"
                gw, gh, merged_frames = encode_transparent_gif(
                    frames=frames,
                    out_path=gif_path,
                    fps=int(rinfo.get("fps", args.fps)),
                    alpha_threshold=args.alpha_threshold,
                )

                # Optionally keep raw PNG frame sequence
                if args.keep_frames:
                    dest_fdir = anim_frames_dir / name
                    dest_fdir.mkdir(parents=True, exist_ok=True)
                    for idx, fr in enumerate(frames):
                        fr.save(dest_fdir / f"frame_{idx:04d}.png", format="PNG")

                # Representative static PNG: prefer official client thumbnail from Emotion.spriteatlasv2 if present
                png_path = anim_png_dir / f"{name}.png"
                thumb_candidates = [
                    f"img_{name}".lower(),
                    name.lower(),
                ]
                thumb_source = "rendered_frame"
                thumb_sp = None
                for tc in thumb_candidates:
                    if tc in emotion_atlas_by_lower:
                        thumb_sp = emotion_atlas_by_lower[tc]
                        break

                if thumb_sp is not None:
                    used_atlas_sprite_names.add(thumb_sp.read().m_Name)
                    thumb_img = resolver.get_sprite_image(thumb_sp, restore_rect=True)
                    thumb_img.save(png_path, format="PNG")
                    thumb_source = "atlas_thumbnail"
                else:
                    best_i = _pick_best_frame_index(frames)
                    frames[best_i].save(png_path, format="PNG")

                meta_update = {
                    "width": gw,
                    "height": gh,
                    "fps": int(rinfo.get("fps", args.fps)),
                    "frame_count": len(frames),
                    "gif_frames": merged_frames,
                    "duration": rinfo.get("duration"),
                    "thumbnail_source": thumb_source,
                }
                if args.keep_frames:
                    meta_update["frames_dir"] = f"animated/frames/{name}"
                return (name, meta_update, None)

            max_workers = min(8, max(2, (os.cpu_count() or 4)))
            done_gif = 0
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
                for name, meta_update, err in pool.map(process_animated_job, animated_jobs):
                    if err:
                        failed_items.append({"id": name, "type": manifest_items[name]["type"], "error": err})
                    else:
                        manifest_items[name].update(meta_update or {})
                        done_gif += 1
            print(f"[gif] Successfully encoded {done_gif}/{len(animated_jobs)} animated GIFs")

        # 6. Export any extra standalone emotion sprites in Emotion.spriteatlasv2 not referenced by prefabs
        extra_count = 0
        if (
            cfg.get("extract_extra_atlas", True)
            and not args.no_extra_atlas
            and args.only == "all"
            and not args.filter
        ):
            # Also exclude animation sub-frames (PPtrCurve sprites) from extra_atlas
            for o in env.objects:
                if o.type.name == "AnimationClip":
                    c = o.read()
                    for p in c.m_ClipBindingConstant.pptrCurveMapping:
                        if p.path_id != 0:
                            sp_o = resolver.resolve_pptr_obj(p)
                            if sp_o is not None:
                                used_atlas_sprite_names.add(sp_o.read().m_Name)

            extras = sorted(set(emotion_atlas_sprites.keys()) - used_atlas_sprite_names)
            # Only export whole standalone emotion icons (skip individual body parts / FX fragments)
            standalone_extras = [
                s
                for s in extras
                if s.lower().startswith("img_emotion") and not re.search(r"_\d{2}$", s)
            ]
            if standalone_extras:
                extra_atlas_dir.mkdir(parents=True, exist_ok=True)
                for sname in standalone_extras:
                    sp_obj = emotion_atlas_sprites[sname]
                    im = resolver.get_sprite_image(sp_obj, restore_rect=True)
                    safe_s = _safe_filename(sname)
                    im.save(extra_atlas_dir / f"{safe_s}.png", format="PNG")
                    extra_count += 1
                print(f"[extra] Exported {extra_count} extra standalone sprites from Emotion.spriteatlasv2")

        # 7. Write manifest.json
        anim_spine_ok = sum(
            1
            for m in manifest_items.values()
            if m["type"] == "animated_spine" and "gif_frames" in m
        )
        anim_unity_ok = sum(
            1
            for m in manifest_items.values()
            if m["type"] == "animated_unity" and "gif_frames" in m
        )

        manifest = {
            "client": asdict(client),
            "options": {
                "fps": args.fps,
                "size": args.size,
                "alpha_threshold": args.alpha_threshold,
                "only": args.only,
                "filter": args.filter,
                "keep_frames": args.keep_frames,
            },
            "summary": {
                "total_extracted": static_count + anim_spine_ok + anim_unity_ok,
                "static_count": static_count,
                "animated_spine_count": anim_spine_ok,
                "animated_unity_count": anim_unity_ok,
                "extra_atlas_count": extra_count,
                "skipped_empty_count": len(skipped_empty),
                "failed_count": len(failed_items),
                "elapsed_seconds": round(time.time() - t_start, 2),
            },
            "items": sorted(manifest_items.values(), key=lambda x: x["id"]),
            "skipped_empty": skipped_empty,
            "failed": failed_items,
        }
        out_root.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

        elapsed = time.time() - t_start
        print("=" * 64)
        print(f"DONE in {elapsed:.1f}s!")
        print(f"  Static PNGs        : {static_count} -> {static_dir}")
        print(f"  Animated GIFs      : {anim_spine_ok} Spine + {anim_unity_ok} Unity -> {anim_gif_dir}")
        print(f"  Animated PNGs      : {anim_spine_ok + anim_unity_ok} -> {anim_png_dir}")
        if extra_count:
            print(f"  Extra Atlas PNGs   : {extra_count} -> {extra_atlas_dir}")
        if skipped_empty:
            print(f"  Skipped (empty)    : {len(skipped_empty)} (client placeholder prefabs)")
        if failed_items:
            print(f"  Failed             : {len(failed_items)} (see manifest.json)")
        print(f"  Manifest           : {manifest_path}")
        print("=" * 64)
        return 0 if not failed_items else 1
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
