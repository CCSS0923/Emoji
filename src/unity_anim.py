"""Unity AnimationClip curve evaluator and UI scene-graph exporter for animated emotions."""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path
from typing import Any, Optional

from .sprite_extractor import AssetResolver


# Known Unity AnimationClip attribute hashes
ATTR_MAP: dict[int, str] = {
    1: "localPosition",
    2: "localRotation",
    3: "localScale",
    4: "localEuler",
    zlib.crc32(b"m_IsActive"): "isActive",
    zlib.crc32(b"m_Enabled"): "enabled",
    zlib.crc32(b"m_Sprite"): "sprite",
    zlib.crc32(b"m_Alpha"): "canvasGroupAlpha",
    zlib.crc32(b"m_AnchoredPosition.x"): "anchoredPosition.x",
    zlib.crc32(b"m_AnchoredPosition.y"): "anchoredPosition.y",
    zlib.crc32(b"m_SizeDelta.x"): "sizeDelta.x",
    zlib.crc32(b"m_SizeDelta.y"): "sizeDelta.y",
    zlib.crc32(b"m_Pivot.x"): "pivot.x",
    zlib.crc32(b"m_Pivot.y"): "pivot.y",
    zlib.crc32(b"m_AnchorMin.x"): "anchorMin.x",
    zlib.crc32(b"m_AnchorMin.y"): "anchorMin.y",
    zlib.crc32(b"m_AnchorMax.x"): "anchorMax.x",
    zlib.crc32(b"m_AnchorMax.y"): "anchorMax.y",
    zlib.crc32(b"m_LocalPosition.x"): "localPosition.x",
    zlib.crc32(b"m_LocalPosition.y"): "localPosition.y",
    zlib.crc32(b"m_LocalPosition.z"): "localPosition.z",
    zlib.crc32(b"m_Color.r"): "color.r",
    zlib.crc32(b"m_Color.g"): "color.g",
    zlib.crc32(b"m_Color.b"): "color.b",
    zlib.crc32(b"m_Color.a"): "color.a",
    zlib.crc32(b"m_FillAmount"): "fillAmount",
    zlib.crc32(b"m_ShowMaskGraphic"): "showMaskGraphic",
}


def _quat_to_euler_deg(qx: float, qy: float, qz: float, qw: float) -> tuple[float, float, float]:
    """Convert quaternion to (x, y, z) Euler angles in degrees (matching Unity ZXY/2D UI)."""
    # Roll (x)
    sinr_cosp = 2.0 * (qw * qx + qy * qz)
    cosr_cosp = 1.0 - 2.0 * (qx * qx + qy * qy)
    rx = math.degrees(math.atan2(sinr_cosp, cosr_cosp))
    # Pitch (y)
    sinp = 2.0 * (qw * qy - qz * qx)
    sinp = max(-1.0, min(1.0, sinp))
    ry = math.degrees(math.asin(sinp))
    # Yaw (z)
    siny_cosp = 2.0 * (qw * qz + qx * qy)
    cosy_cosp = 1.0 - 2.0 * (qy * qy + qz * qz)
    rz = math.degrees(math.atan2(siny_cosp, cosy_cosp))
    return (rx, ry, rz)


def _binding_dim(b: Any) -> int:
    if b.isPPtrCurve:
        return 1
    if b.attribute in (1, 3, 4):
        return 3
    if b.attribute == 2:
        return 4
    return 1


class ClipEvaluator:
    """Evaluates Unity AnimationClip (StreamedClip + DenseClip + ConstantClip + PPtrCurve)."""

    def __init__(self, clip_obj: Any, resolver: AssetResolver) -> None:
        self.clip = clip_obj.read()
        self.clip_obj = clip_obj
        self.resolver = resolver
        self.duration: float = float(self.clip.m_MuscleClip.m_StopTime)
        if self.duration <= 0.0:
            self.duration = 1.0

        data = self.clip.m_MuscleClip.m_Clip.data
        self.sc = data.m_StreamedClip
        self.dc = data.m_DenseClip
        self.cc = data.m_ConstantClip
        self.bindings = self.clip.m_ClipBindingConstant.genericBindings
        self.pptr_mapping = self.clip.m_ClipBindingConstant.pptrCurveMapping

        # Decode StreamedClip into per-curve sorted key lists
        self.streamed_curves: dict[int, list[tuple[float, float, float, float, float]]] = {}
        raw = self.sc.data
        pos = 0
        n_raw = len(raw)
        while pos + 1 < n_raw:
            t = struct.unpack("f", struct.pack("I", raw[pos]))[0]
            cnt = raw[pos + 1]
            pos += 2
            for _ in range(cnt):
                if pos + 5 > n_raw:
                    break
                idx = raw[pos]
                c0 = struct.unpack("f", struct.pack("I", raw[pos + 1]))[0]
                c1 = struct.unpack("f", struct.pack("I", raw[pos + 2]))[0]
                c2 = struct.unpack("f", struct.pack("I", raw[pos + 3]))[0]
                c3 = struct.unpack("f", struct.pack("I", raw[pos + 4]))[0]
                pos += 5
                self.streamed_curves.setdefault(idx, []).append((t, c0, c1, c2, c3))

        # Precompute binding -> (curve_start_index, dim, is_pptr, prop_name, script_name)
        self.curve_specs: list[dict[str, Any]] = []
        float_cursor = 0
        pptr_cursor = 0
        sc_count = int(self.sc.curveCount)
        for b in self.bindings:
            dim = _binding_dim(b)
            prop = ATTR_MAP.get(int(b.attribute), "")
            script_name = ""
            if getattr(b, "script", None) and b.script.path_id != 0:
                s_obj = resolver.resolve_pptr_obj(b.script)
                if s_obj is not None:
                    script_name = s_obj.read().m_ClassName

            if b.isPPtrCurve:
                self.curve_specs.append(
                    {
                        "path_hash": int(b.path),
                        "prop": prop,
                        "is_pptr": True,
                        "curve_idx": sc_count + pptr_cursor,
                        "dim": 1,
                        "script_name": script_name,
                        "type_id": int(b.typeID),
                    }
                )
                pptr_cursor += 1
            else:
                self.curve_specs.append(
                    {
                        "path_hash": int(b.path),
                        "prop": prop,
                        "is_pptr": False,
                        "curve_idx": float_cursor,
                        "dim": dim,
                        "script_name": script_name,
                        "type_id": int(b.typeID),
                    }
                )
                float_cursor += dim

    def _eval_streamed(self, curve_idx: int, t: float, step_only: bool = False) -> Optional[float]:
        keys = self.streamed_curves.get(curve_idx)
        if not keys:
            return None
        chosen = keys[0]
        for k in keys:
            if k[0] <= t + 1e-6:
                chosen = k
            else:
                break
        tk, c0, c1, c2, c3 = chosen
        if step_only or tk < -1e30 or tk > 1e30:
            return c3
        dt = max(0.0, t - tk)
        return ((c0 * dt + c1) * dt + c2) * dt + c3

    def _eval_float_curve(self, curve_idx: int, t: float) -> float:
        sc_count = int(self.sc.curveCount)
        dc_count = int(self.dc.m_CurveCount)
        if curve_idx < sc_count:
            v = self._eval_streamed(curve_idx, t, step_only=False)
            return 0.0 if v is None else float(v)
        elif curve_idx < sc_count + dc_count:
            d_idx = curve_idx - sc_count
            frame_count = int(self.dc.m_FrameCount)
            if frame_count <= 0:
                return 0.0
            rate = float(self.dc.m_SampleRate) or 60.0
            begin = float(self.dc.m_BeginTime)
            fpos = max(0.0, (t - begin) * rate)
            f0 = min(frame_count - 1, int(math.floor(fpos)))
            f1 = min(frame_count - 1, f0 + 1)
            frac = fpos - f0
            samples = self.dc.m_SampleArray
            v0 = float(samples[f0 * dc_count + d_idx])
            v1 = float(samples[f1 * dc_count + d_idx])
            return v0 + (v1 - v0) * frac
        else:
            c_idx = curve_idx - sc_count - dc_count
            if 0 <= c_idx < len(self.cc.data):
                return float(self.cc.data[c_idx])
            return 0.0

    def evaluate_at(self, t: float) -> dict[int, dict[str, Any]]:
        """Evaluate all bindings at timestamp t -> {path_hash: {prop_key: value}}."""
        out: dict[int, dict[str, Any]] = {}
        for spec in self.curve_specs:
            prop = spec["prop"]
            if not prop:
                continue
            ph = spec["path_hash"]
            slot = out.setdefault(ph, {})
            if spec["is_pptr"]:
                raw_v = self._eval_streamed(spec["curve_idx"], t, step_only=True)
                idx = int(round(raw_v)) if raw_v is not None else 0
                if 0 <= idx < len(self.pptr_mapping):
                    pptr = self.pptr_mapping[idx]
                    if pptr.path_id != 0:
                        sp_obj = self.resolver.resolve_pptr_obj(pptr)
                        if sp_obj is not None:
                            slot["sprite_key"] = (
                                getattr(sp_obj.assets_file, "name", ""),
                                sp_obj.path_id,
                            )
            else:
                cidx = spec["curve_idx"]
                dim = spec["dim"]
                if dim == 1:
                    val = self._eval_float_curve(cidx, t)
                    if prop == "enabled":
                        # Distinguish which component m_Enabled targets
                        sn = spec["script_name"]
                        if sn == "Image":
                            slot["imageEnabled"] = val > 0.5
                        elif sn in ("Mask", "SoftMask"):
                            slot["maskEnabled"] = val > 0.5
                        elif sn == "RectMask2D":
                            slot["rectMaskEnabled"] = val > 0.5
                    else:
                        slot[prop] = val
                elif dim == 3:
                    slot[prop] = [
                        self._eval_float_curve(cidx, t),
                        self._eval_float_curve(cidx + 1, t),
                        self._eval_float_curve(cidx + 2, t),
                    ]
                elif dim == 4:
                    qx = self._eval_float_curve(cidx, t)
                    qy = self._eval_float_curve(cidx + 1, t)
                    qz = self._eval_float_curve(cidx + 2, t)
                    qw = self._eval_float_curve(cidx + 3, t)
                    slot["localEuler"] = list(_quat_to_euler_deg(qx, qy, qz, qw))
        return out


def _is_additive_material(resolver: AssetResolver, owner_af: Any, mat_pptr: Optional[dict[str, Any]]) -> bool:
    mat_obj = resolver.resolve_pptr_dict(owner_af, mat_pptr)
    if mat_obj is None:
        return False
    try:
        mat = mat_obj.read()
        name = (getattr(mat, "m_Name", "") or "").lower()
        if "add" in name or "glow" in name:
            return True
        if getattr(mat, "m_Shader", None) and mat.m_Shader.path_id != 0:
            sh_obj = resolver.resolve_pptr_obj(mat.m_Shader)
            if sh_obj is not None:
                sname = (getattr(sh_obj.read(), "m_Name", "") or "").lower()
                if "add" in sname:
                    return True
    except Exception:
        pass
    return False


def build_unity_anim_job(
    prefab_name: str,
    root_go_obj: Any,
    resolver: AssetResolver,
    sprite_export_dir: Path,
    exported_sprites: dict[tuple[str, int], str],
    fps: int = 25,
) -> Optional[dict[str, Any]]:
    """Build a JSON-serializable Unity UI animation job for the Canvas2D runner."""
    sprite_export_dir.mkdir(parents=True, exist_ok=True)

    def ensure_sprite_file(sp_obj: Any) -> Optional[str]:
        if sp_obj is None:
            return None
        key = (getattr(sp_obj.assets_file, "name", ""), sp_obj.path_id)
        if key not in exported_sprites:
            img = resolver.get_sprite_image(sp_obj, restore_rect=True)
            fname = f"sp_{abs(hash(key)):016x}.png"
            out_path = sprite_export_dir / fname
            img.save(out_path, format="PNG")
            exported_sprites[key] = fname
        return exported_sprites[key]

    animator_go_id: Optional[int] = None
    clip_obj: Optional[Any] = None

    # Walk prefab tree to collect nodes and locate Animator + AnimationClip
    nodes_by_id: dict[int, dict[str, Any]] = {}
    node_rel_hash: dict[int, int] = {}

    def walk(go_pptr: Any, rel_from_anim: Optional[str]) -> dict[str, Any]:
        nonlocal animator_go_id, clip_obj
        go_obj = resolver.resolve_pptr_obj(go_pptr) or go_pptr
        go = go_obj.read()
        node_id = len(nodes_by_id)

        rt = None
        image_data = None
        cg_alpha = 1.0
        rect_mask = None
        mask_data = None
        found_animator_here = False

        for c in go.m_Component:
            comp_obj = resolver.resolve_pptr_obj(c.component) or c.component
            tname = comp_obj.type.name
            if tname in ("RectTransform", "Transform"):
                rt = comp_obj.read()
            elif tname == "CanvasGroup":
                cg = comp_obj.read()
                cg_alpha = float(getattr(cg, "m_Alpha", 1.0))
            elif tname == "Animator":
                found_animator_here = True
                animator_go_id = node_id
                anim = comp_obj.read()
                if anim.m_Controller.path_id != 0:
                    ac_obj = resolver.resolve_pptr_obj(anim.m_Controller)
                    if ac_obj is not None:
                        ac = ac_obj.read()
                        clips = [
                            resolver.resolve_pptr_obj(p)
                            for p in ac.m_AnimationClips
                            if p.path_id != 0
                        ]
                        clips = [x for x in clips if x is not None]
                        if len(clips) == 1:
                            clip_obj = clips[0]
                        elif len(clips) > 1:
                            # Prefer clip matching prefab name
                            matched = [
                                x for x in clips if x.read().m_Name.lower() == prefab_name.lower()
                            ]
                            clip_obj = matched[0] if matched else clips[0]
            elif tname == "MonoBehaviour":
                sn = resolver.get_script_name(comp_obj)
                if sn == "Image":
                    tt = comp_obj.read_typetree()
                    sp_obj = resolver.resolve_pptr_dict(comp_obj.assets_file, tt.get("m_Sprite"))
                    sp_file = ensure_sprite_file(sp_obj)
                    col = tt.get("m_Color", {"r": 1.0, "g": 1.0, "b": 1.0, "a": 1.0})
                    image_data = {
                        "enabled": bool(tt.get("m_Enabled", 1)),
                        "sprite": sp_file,
                        "color": [
                            float(col.get("r", 1.0)),
                            float(col.get("g", 1.0)),
                            float(col.get("b", 1.0)),
                            float(col.get("a", 1.0)),
                        ],
                        "preserveAspect": bool(tt.get("m_PreserveAspect", 0)),
                        "imageType": int(tt.get("m_Type", 0)),
                        "fillMethod": int(tt.get("m_FillMethod", 4)),
                        "fillAmount": float(tt.get("m_FillAmount", 1.0)),
                        "fillClockwise": bool(tt.get("m_FillClockwise", 1)),
                        "fillOrigin": int(tt.get("m_FillOrigin", 0)),
                        "additive": _is_additive_material(
                            resolver, comp_obj.assets_file, tt.get("m_Material")
                        ),
                    }
                elif sn == "RectMask2D":
                    tt = comp_obj.read_typetree()
                    pad = tt.get("m_Padding", {"x": 0.0, "y": 0.0, "z": 0.0, "w": 0.0})
                    rect_mask = {
                        "enabled": bool(tt.get("m_Enabled", 1)),
                        "padding": [
                            float(pad.get("x", 0.0)),
                            float(pad.get("y", 0.0)),
                            float(pad.get("z", 0.0)),
                            float(pad.get("w", 0.0)),
                        ],
                    }
                elif sn in ("Mask", "SoftMask"):
                    tt = comp_obj.read_typetree()
                    mask_data = {
                        "enabled": bool(tt.get("m_Enabled", 1)),
                        "showMaskGraphic": bool(tt.get("m_ShowMaskGraphic", 1)),
                        "isSoft": sn == "SoftMask",
                    }

        # Determine relative path from Animator GameObject
        my_rel: Optional[str]
        if found_animator_here:
            my_rel = ""
        elif rel_from_anim is not None:
            my_rel = go.m_Name if rel_from_anim == "" else f"{rel_from_anim}/{go.m_Name}"
        else:
            my_rel = None

        if my_rel is not None:
            node_rel_hash[node_id] = 0 if my_rel == "" else zlib.crc32(my_rel.encode("utf-8"))

        # Extract RectTransform / Transform defaults
        if rt is not None and hasattr(rt, "m_AnchorMin"):
            q = rt.m_LocalRotation
            ex, ey, ez = _quat_to_euler_deg(q.x, q.y, q.z, q.w)
            t_data = {
                "isRect": True,
                "anchorMin": [float(rt.m_AnchorMin.x), float(rt.m_AnchorMin.y)],
                "anchorMax": [float(rt.m_AnchorMax.x), float(rt.m_AnchorMax.y)],
                "anchoredPosition": [float(rt.m_AnchoredPosition.x), float(rt.m_AnchoredPosition.y)],
                "sizeDelta": [float(rt.m_SizeDelta.x), float(rt.m_SizeDelta.y)],
                "pivot": [float(rt.m_Pivot.x), float(rt.m_Pivot.y)],
                "localPosition": [float(rt.m_LocalPosition.x), float(rt.m_LocalPosition.y), float(rt.m_LocalPosition.z)],
                "localScale": [float(rt.m_LocalScale.x), float(rt.m_LocalScale.y), float(rt.m_LocalScale.z)],
                "localEuler": [ex, ey, ez],
            }
        elif rt is not None:
            q = rt.m_LocalRotation
            ex, ey, ez = _quat_to_euler_deg(q.x, q.y, q.z, q.w)
            t_data = {
                "isRect": False,
                "anchorMin": [0.5, 0.5],
                "anchorMax": [0.5, 0.5],
                "anchoredPosition": [float(rt.m_LocalPosition.x), float(rt.m_LocalPosition.y)],
                "sizeDelta": [0.0, 0.0],
                "pivot": [0.5, 0.5],
                "localPosition": [float(rt.m_LocalPosition.x), float(rt.m_LocalPosition.y), float(rt.m_LocalPosition.z)],
                "localScale": [float(rt.m_LocalScale.x), float(rt.m_LocalScale.y), float(rt.m_LocalScale.z)],
                "localEuler": [ex, ey, ez],
            }
        else:
            t_data = {
                "isRect": True,
                "anchorMin": [0.5, 0.5],
                "anchorMax": [0.5, 0.5],
                "anchoredPosition": [0.0, 0.0],
                "sizeDelta": [128.0, 128.0],
                "pivot": [0.5, 0.5],
                "localPosition": [0.0, 0.0, 0.0],
                "localScale": [1.0, 1.0, 1.0],
                "localEuler": [0.0, 0.0, 0.0],
            }

        node: dict[str, Any] = {
            "id": node_id,
            "name": go.m_Name,
            "active": bool(go.m_IsActive),
            "transform": t_data,
            "canvasGroupAlpha": cg_alpha,
            "image": image_data,
            "rectMask2D": rect_mask,
            "mask": mask_data,
            "children": [],
        }
        nodes_by_id[node_id] = node

        if rt is not None:
            for ch in rt.m_Children:
                ch_rt = resolver.resolve_pptr_obj(ch)
                if ch_rt is not None:
                    ch_node = walk(ch_rt.read().m_GameObject, my_rel)
                    node["children"].append(ch_node)
        return node

    root_tree = walk(root_go_obj, None)
    if clip_obj is None:
        return None

    evaluator = ClipEvaluator(clip_obj, resolver)
    duration = evaluator.duration
    frame_count = max(2, int(round(duration * fps)))
    # Build hash -> list of node_ids (multiple sibling nodes could theoretically share a name)
    hash_to_nodes: dict[int, list[int]] = {}
    for nid, h in node_rel_hash.items():
        hash_to_nodes.setdefault(h, []).append(nid)

    # Pre-export all sprites referenced in PPtrCurve mapping
    pptr_key_to_file: dict[tuple[str, int], str] = {}
    for pptr in evaluator.pptr_mapping:
        if pptr.path_id != 0:
            sp_obj = resolver.resolve_pptr_obj(pptr)
            if sp_obj is not None:
                sf = ensure_sprite_file(sp_obj)
                if sf:
                    pptr_key_to_file[(getattr(sp_obj.assets_file, "name", ""), sp_obj.path_id)] = sf

    frames: list[dict[str, dict[str, Any]]] = []
    for i in range(frame_count):
        t = (i / fps) if frame_count > 1 else 0.0
        if t > duration:
            t = duration
        eval_map = evaluator.evaluate_at(t)
        frame_overrides: dict[str, dict[str, Any]] = {}
        for ph, props in eval_map.items():
            nids = hash_to_nodes.get(ph)
            if not nids:
                continue
            clean_props: dict[str, Any] = {}
            for k, v in props.items():
                if k == "sprite_key":
                    sf = pptr_key_to_file.get(v)
                    if sf:
                        clean_props["sprite"] = sf
                else:
                    clean_props[k] = v
            if clean_props:
                for nid in nids:
                    frame_overrides[str(nid)] = clean_props
        frames.append(frame_overrides)

    return {
        "kind": "unity",
        "name": prefab_name,
        "duration": round(duration, 4),
        "fps": fps,
        "frameCount": frame_count,
        "tree": root_tree,
        "frames": frames,
    }
