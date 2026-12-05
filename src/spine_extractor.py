"""Spine 4.2.43 SkeletonGraphic extractor with exact Unity RectTransform & RectMask2D framing."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional

from .sprite_extractor import AssetResolver


def _compute_rect_in_parent(
    parent_w: float,
    parent_h: float,
    parent_piv_x: float,
    parent_piv_y: float,
    anc_min: tuple[float, float],
    anc_max: tuple[float, float],
    anc_pos: tuple[float, float],
    size_delta: tuple[float, float],
    pivot: tuple[float, float],
) -> tuple[float, float, float, float]:
    """Return (pivot_x_in_parent, pivot_y_in_parent, width, height) in Unity UI Y-up coordinates."""
    # Parent rect spans [-parent_piv_x * parent_w, (1 - parent_piv_x) * parent_w]
    p_left = -parent_piv_x * parent_w
    p_bottom = -parent_piv_y * parent_h

    ax0 = p_left + anc_min[0] * parent_w
    ax1 = p_left + anc_max[0] * parent_w
    ay0 = p_bottom + anc_min[1] * parent_h
    ay1 = p_bottom + anc_max[1] * parent_h

    w = (ax1 - ax0) + size_delta[0]
    h = (ay1 - ay0) + size_delta[1]

    # Pivot position relative to anchor reference point
    ref_x = ax0 + (ax1 - ax0) * pivot[0]
    ref_y = ay0 + (ay1 - ay0) * pivot[1]
    px = ref_x + anc_pos[0]
    py = ref_y + anc_pos[1]
    return (px, py, w, h)


def _extract_material_textures(resolver: AssetResolver, mat_obj: Any) -> list[Any]:
    """Return Texture2D ObjectReaders referenced by a Material's _MainTex (or first TexEnv)."""
    if mat_obj is None:
        return []
    mat = mat_obj.read()
    texs: list[Any] = []
    saved = getattr(mat, "m_SavedProperties", None)
    if saved is None:
        return []
    tex_envs = getattr(saved, "m_TexEnvs", None)
    if not tex_envs:
        return []

    items = tex_envs.items() if isinstance(tex_envs, dict) else tex_envs
    # Prefer _MainTex first
    for name, env_val in items:
        tex_pptr = getattr(env_val, "m_Texture", None)
        if tex_pptr and tex_pptr.path_id != 0:
            t_obj = resolver.resolve_pptr_obj(tex_pptr)
            if t_obj is not None:
                if name == "_MainTex":
                    texs.insert(0, t_obj)
                else:
                    texs.append(t_obj)
    return texs


def _parse_atlas_page_names(atlas_text: str) -> list[str]:
    """Extract page image filenames declared in a Spine .atlas file."""
    pages: list[str] = []
    lines = atlas_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    prev_empty = True
    for line in lines:
        s = line.strip()
        if not s:
            prev_empty = True
            continue
        if prev_empty and not s.startswith("size:") and ":" not in s:
            pages.append(s)
        prev_empty = False
    return pages


def build_spine_job(
    prefab_name: str,
    root_go_obj: Any,
    resolver: AssetResolver,
    spine_export_dir: Path,
    exported_files: dict[tuple[str, int], str],
    fps: int = 25,
) -> Optional[dict[str, Any]]:
    """Extract a Spine 4.2 SkeletonGraphic prefab into a renderer job dict."""
    spine_export_dir.mkdir(parents=True, exist_ok=True)

    # Walk hierarchy tracking RectTransform layout to locate SkeletonGraphic and any RectMask2D
    chain: list[dict[str, Any]] = []
    found_sg_chain: Optional[list[dict[str, Any]]] = None
    found_sg_tt: Optional[dict[str, Any]] = None
    found_sg_af: Optional[Any] = None

    def walk(go_pptr: Any, parent_state: Optional[dict[str, Any]]) -> None:
        nonlocal found_sg_chain, found_sg_tt, found_sg_af
        if found_sg_chain is not None:
            return
        go_obj = resolver.resolve_pptr_obj(go_pptr) or go_pptr
        go = go_obj.read()
        if not go.m_IsActive:
            return

        rt = None
        rect_mask_tt = None
        sg_tt = None
        sg_af = None

        for c in go.m_Component:
            comp_obj = resolver.resolve_pptr_obj(c.component) or c.component
            tname = comp_obj.type.name
            if tname in ("RectTransform", "Transform"):
                rt = comp_obj.read()
            elif tname == "MonoBehaviour":
                sn = resolver.get_script_name(comp_obj)
                if sn == "RectMask2D":
                    rect_mask_tt = comp_obj.read_typetree()
                elif sn == "SkeletonGraphic":
                    sg_tt = comp_obj.read_typetree()
                    sg_af = comp_obj.assets_file

        if rt is None:
            return

        if hasattr(rt, "m_AnchorMin"):
            anc_min = (float(rt.m_AnchorMin.x), float(rt.m_AnchorMin.y))
            anc_max = (float(rt.m_AnchorMax.x), float(rt.m_AnchorMax.y))
            anc_pos = (float(rt.m_AnchoredPosition.x), float(rt.m_AnchoredPosition.y))
            size_delta = (float(rt.m_SizeDelta.x), float(rt.m_SizeDelta.y))
            pivot = (float(rt.m_Pivot.x), float(rt.m_Pivot.y))
        else:
            anc_min = (0.5, 0.5)
            anc_max = (0.5, 0.5)
            anc_pos = (float(rt.m_LocalPosition.x), float(rt.m_LocalPosition.y))
            size_delta = (0.0, 0.0)
            pivot = (0.5, 0.5)

        scale_x = float(rt.m_LocalScale.x)
        scale_y = float(rt.m_LocalScale.y)

        if parent_state is None:
            w, h = size_delta[0] or 128.0, size_delta[1] or 128.0
            world_x, world_y = 0.0, 0.0
            world_sx, world_sy = scale_x, scale_y
        else:
            px, py, w, h = _compute_rect_in_parent(
                parent_state["w"],
                parent_state["h"],
                parent_state["pivot"][0],
                parent_state["pivot"][1],
                anc_min,
                anc_max,
                anc_pos,
                size_delta,
                pivot,
            )
            world_x = parent_state["world_x"] + px * parent_state["world_sx"]
            world_y = parent_state["world_y"] + py * parent_state["world_sy"]
            world_sx = parent_state["world_sx"] * scale_x
            world_sy = parent_state["world_sy"] * scale_y

        state = {
            "name": go.m_Name,
            "w": w,
            "h": h,
            "pivot": pivot,
            "world_x": world_x,
            "world_y": world_y,
            "world_sx": world_sx,
            "world_sy": world_sy,
            "rect_mask": rect_mask_tt,
        }
        chain.append(state)

        if sg_tt is not None:
            found_sg_chain = list(chain)
            found_sg_tt = sg_tt
            found_sg_af = sg_af
            chain.pop()
            return

        for ch in rt.m_Children:
            ch_rt = resolver.resolve_pptr_obj(ch)
            if ch_rt is not None:
                walk(ch_rt.read().m_GameObject, state)

        chain.pop()

    walk(root_go_obj, None)
    if found_sg_tt is None or found_sg_chain is None or found_sg_af is None:
        return None

    sda_obj = resolver.resolve_pptr_dict(found_sg_af, found_sg_tt.get("skeletonDataAsset"))
    if sda_obj is None:
        return None
    sda_tt = sda_obj.read_typetree()
    sda_scale = float(sda_tt.get("scale", 0.01))

    # Extract Skeleton JSON TextAsset
    sjson_obj = resolver.resolve_pptr_dict(sda_obj.assets_file, sda_tt.get("skeletonJSON"))
    if sjson_obj is None:
        return None
    sjson_ta = sjson_obj.read()
    sjson_raw = sjson_ta.m_Script
    if isinstance(sjson_raw, bytes):
        sjson_text = sjson_raw.decode("utf-8", errors="replace")
    else:
        sjson_text = str(sjson_raw)

    # Validate JSON & animation name
    sjson_data = json.loads(sjson_text)
    anims = sjson_data.get("animations", {})
    anim_name = str(found_sg_tt.get("startingAnimation", "") or "")
    if anim_name not in anims:
        anim_name = next(iter(anims.keys()), "")
    if not anim_name:
        return None

    json_key = ("json", sjson_obj.path_id)
    if json_key not in exported_files:
        json_fname = f"skel_{abs(sjson_obj.path_id)}.json"
        (spine_export_dir / json_fname).write_text(sjson_text, encoding="utf-8")
        exported_files[json_key] = json_fname
    json_fname = exported_files[json_key]

    # Extract SpineAtlasAsset -> .atlas + Texture2D pages
    atlas_assets = sda_tt.get("atlasAssets", [])
    if not atlas_assets:
        return None
    atlas_asset_obj = resolver.resolve_pptr_dict(sda_obj.assets_file, atlas_assets[0])
    if atlas_asset_obj is None:
        return None
    atlas_tt = atlas_asset_obj.read_typetree()

    atlas_ta_obj = resolver.resolve_pptr_dict(atlas_asset_obj.assets_file, atlas_tt.get("atlasFile"))
    if atlas_ta_obj is None:
        return None
    atlas_ta = atlas_ta_obj.read()
    atlas_raw = atlas_ta.m_Script
    atlas_text = atlas_raw.decode("utf-8", errors="replace") if isinstance(atlas_raw, bytes) else str(atlas_raw)

    # Extract materials -> Texture2D PNGs
    mat_pptrs = atlas_tt.get("materials", [])
    tex_objs: list[Any] = []
    for mp in mat_pptrs:
        m_obj = resolver.resolve_pptr_dict(atlas_asset_obj.assets_file, mp)
        tex_objs.extend(_extract_material_textures(resolver, m_obj))

    # Fallback: check SkeletonGraphic.m_Material if atlas materials empty
    if not tex_objs:
        m_obj = resolver.resolve_pptr_dict(found_sg_af, found_sg_tt.get("m_Material"))
        tex_objs.extend(_extract_material_textures(resolver, m_obj))

    page_names = _parse_atlas_page_names(atlas_text)
    page_file_map: dict[str, str] = {}
    for idx, t_obj in enumerate(tex_objs):
        tex_key = ("tex", t_obj.path_id)
        if tex_key not in exported_files:
            t_img = t_obj.read().image.convert("RGBA")
            tex_fname = f"tex_{abs(t_obj.path_id)}.png"
            t_img.save(spine_export_dir / tex_fname, format="PNG")
            exported_files[tex_key] = tex_fname
        tex_fname = exported_files[tex_key]
        if idx < len(page_names):
            page_file_map[page_names[idx]] = tex_fname
        elif page_names:
            page_file_map[page_names[0]] = tex_fname

    # Rewrite atlas page references to our exact exported PNG filenames so loading never mismatches
    rewritten_atlas = atlas_text.replace("\r\n", "\n").replace("\r", "\n")
    for orig_page, new_fname in page_file_map.items():
        rewritten_atlas = re.sub(
            rf"(?m)^{re.escape(orig_page)}$",
            new_fname,
            rewritten_atlas,
        )

    atlas_key = ("atlas", atlas_ta_obj.path_id)
    if atlas_key not in exported_files:
        atlas_fname = f"atlas_{abs(atlas_ta_obj.path_id)}.atlas"
        with open(spine_export_dir / atlas_fname, "w", encoding="utf-8", newline="\n") as f:
            f.write(rewritten_atlas)
        exported_files[atlas_key] = atlas_fname
    atlas_fname = exported_files[atlas_key]

    # Compute exact Mask (RectMask2D) viewport in Spine skeleton space!
    # In Spine-Unity SkeletonGraphic: 1 spine unit = (sda_scale * 100.0) Unity UI units
    sg_state = found_sg_chain[-1]
    mesh_scale = 100.0
    spine_to_world_x = sda_scale * mesh_scale * sg_state["world_sx"]
    spine_to_world_y = sda_scale * mesh_scale * sg_state["world_sy"]

    # Check if any ancestor has an enabled RectMask2D
    mask_viewport: Optional[dict[str, float]] = None
    mask_nodes = [
        st
        for st in found_sg_chain
        if st["rect_mask"] is not None and bool(st["rect_mask"].get("m_Enabled", 1))
    ]
    if mask_nodes and abs(spine_to_world_x) > 1e-9 and abs(spine_to_world_y) > 1e-9:
        # Intersect all ancestor RectMask2D boxes in world UI space
        m_left = -1e18
        m_right = 1e18
        m_bottom = -1e18
        m_top = 1e18
        for mn in mask_nodes:
            pad = mn["rect_mask"].get("m_Padding", {"x": 0.0, "y": 0.0, "z": 0.0, "w": 0.0})
            l_local = -mn["pivot"][0] * mn["w"] + float(pad.get("x", 0.0))
            r_local = (1.0 - mn["pivot"][0]) * mn["w"] - float(pad.get("z", 0.0))
            b_local = -mn["pivot"][1] * mn["h"] + float(pad.get("y", 0.0))
            t_local = (1.0 - mn["pivot"][1]) * mn["h"] - float(pad.get("w", 0.0))
            wl = mn["world_x"] + l_local * mn["world_sx"]
            wr = mn["world_x"] + r_local * mn["world_sx"]
            wb = mn["world_y"] + b_local * mn["world_sy"]
            wt = mn["world_y"] + t_local * mn["world_sy"]
            m_left = max(m_left, min(wl, wr))
            m_right = min(m_right, max(wl, wr))
            m_bottom = max(m_bottom, min(wb, wt))
            m_top = min(m_top, max(wb, wt))

        if m_right > m_left and m_top > m_bottom:
            # Convert world UI mask rect into Spine skeleton coordinates!
            # world_x_of_spine_pt = sg_state["world_x"] + spine_x * spine_to_world_x
            sx0 = (m_left - sg_state["world_x"]) / spine_to_world_x
            sx1 = (m_right - sg_state["world_x"]) / spine_to_world_x
            sy0 = (m_bottom - sg_state["world_y"]) / spine_to_world_y
            sy1 = (m_top - sg_state["world_y"]) / spine_to_world_y
            mask_viewport = {
                "x": min(sx0, sx1),
                "y": min(sy0, sy1),
                "w": abs(sx1 - sx0),
                "h": abs(sy1 - sy0),
            }

    time_scale = float(found_sg_tt.get("timeScale", 1.0) or 1.0)
    if time_scale <= 0.0:
        time_scale = 1.0

    col = found_sg_tt.get("m_Color", {"r": 1.0, "g": 1.0, "b": 1.0, "a": 1.0})
    scol = found_sg_tt.get("m_SkeletonColor", {"r": 1.0, "g": 1.0, "b": 1.0, "a": 1.0})

    return {
        "kind": "spine",
        "name": prefab_name,
        "fps": fps,
        "jsonFile": json_fname,
        "atlasFile": atlas_fname,
        "animation": anim_name,
        "skin": str(found_sg_tt.get("initialSkinName", "") or ""),
        "timeScale": time_scale,
        "flipX": bool(found_sg_tt.get("initialFlipX", 0)),
        "flipY": bool(found_sg_tt.get("initialFlipY", 0)),
        "color": [
            float(col.get("r", 1.0)) * float(scol.get("r", 1.0)),
            float(col.get("g", 1.0)) * float(scol.get("g", 1.0)),
            float(col.get("b", 1.0)) * float(scol.get("b", 1.0)),
            float(col.get("a", 1.0)) * float(scol.get("a", 1.0)),
        ],
        "viewport": mask_viewport,
    }
