"""Fast Unity Sprite & SpriteAtlas extraction with exact m_Rect restoration."""

from __future__ import annotations

import re
import threading
from typing import Any, Optional

from PIL import Image
from UnityPy.enums import SpritePackingMode, SpritePackingRotation
from UnityPy.export import SpriteHelper


def _extract_cab(path: str) -> Optional[str]:
    m = re.search(r"(CAB-[0-9a-fA-F]+)", path)
    return m.group(1) if m else None


class AssetResolver:
    """Fast O(1) PPtr resolver and cached Sprite extractor across loaded UnityPy bundles."""

    def __init__(self, env: Any) -> None:
        self.env = env
        self.cab_files: dict[str, Any] = {}
        self.all_objects_by_cab: dict[str, dict[int, Any]] = {}
        self._atlas_rd_cache: dict[tuple[str, int], dict[Any, Any]] = {}
        self._atlas_by_name: dict[tuple[str, str], Any] = {}
        self._tex_cache: dict[tuple[str, int, int], Image.Image] = {}
        self._sprite_img_cache: dict[tuple[str, int, bool], Image.Image] = {}
        self._lock = threading.Lock()

        for af in env.files.values():
            if hasattr(af, "files"):
                for cname, inner in af.files.items():
                    if hasattr(inner, "objects"):
                        self.cab_files[cname] = inner
                        self.all_objects_by_cab[cname] = inner.objects
            elif hasattr(af, "objects"):
                cname = getattr(af, "name", str(id(af)))
                self.cab_files[cname] = af
                self.all_objects_by_cab[cname] = af.objects

    def resolve_pptr(self, owner_assets_file: Any, file_id: int, path_id: int) -> Optional[Any]:
        """Resolve a (file_id, path_id) pair relative to owner_assets_file."""
        if not path_id:
            return None
        if file_id == 0:
            return owner_assets_file.objects.get(path_id)
        try:
            ext = owner_assets_file.externals[file_id - 1]
            cab = _extract_cab(ext.path)
            if cab and cab in self.all_objects_by_cab:
                obj = self.all_objects_by_cab[cab].get(path_id)
                if obj is not None:
                    return obj
        except (IndexError, AttributeError):
            pass

        # Fallback: scan all loaded CABs
        for objs in self.all_objects_by_cab.values():
            obj = objs.get(path_id)
            if obj is not None:
                return obj
        return None

    def resolve_pptr_dict(self, owner_assets_file: Any, pptr_dict: Optional[dict[str, Any]]) -> Optional[Any]:
        if not pptr_dict:
            return None
        return self.resolve_pptr(
            owner_assets_file,
            int(pptr_dict.get("m_FileID", 0)),
            int(pptr_dict.get("m_PathID", 0)),
        )

    def resolve_pptr_obj(self, pptr: Any) -> Optional[Any]:
        if pptr is None:
            return None
        # If already an ObjectReader (not a PPtr), return it directly
        if hasattr(pptr, "read_typetree") and not hasattr(pptr, "file_id"):
            return pptr
        pid = getattr(pptr, "path_id", 0)
        if pid == 0:
            return None
        af = getattr(pptr, "assetsfile", None) or getattr(pptr, "assets_file", None)
        fid = getattr(pptr, "file_id", 0)
        if af is not None:
            return self.resolve_pptr(af, fid, pid)
        # Fallback: scan all CABs
        for objs in self.all_objects_by_cab.values():
            obj = objs.get(pid)
            if obj is not None:
                return obj
        return None

    def get_script_name(self, mb_obj: Any) -> str:
        """Return the C# class name for a MonoBehaviour ObjectReader."""
        try:
            d = mb_obj.read()
            if hasattr(d, "m_Script") and d.m_Script.path_id != 0:
                s_obj = self.resolve_pptr_obj(d.m_Script)
                if s_obj is not None:
                    return s_obj.read().m_ClassName
                return d.m_Script.read().m_ClassName
        except Exception:
            pass
        return ""

    def _get_atlas_rd_map(self, atlas_obj: Any) -> dict[Any, Any]:
        key = (getattr(atlas_obj.assets_file, "name", ""), atlas_obj.path_id)
        if key not in self._atlas_rd_cache:
            sa = atlas_obj.read()
            self._atlas_rd_cache[key] = dict(sa.m_RenderDataMap)
        return self._atlas_rd_cache[key]

    def _find_atlas_for_sprite(self, sprite_obj: Any, sp: Any) -> Optional[Any]:
        if getattr(sp, "m_SpriteAtlas", None) and sp.m_SpriteAtlas.path_id != 0:
            return self.resolve_pptr_obj(sp.m_SpriteAtlas)
        tags = getattr(sp, "m_AtlasTags", None)
        if tags:
            af_name = getattr(sprite_obj.assets_file, "name", "")
            tag = tags[0]
            cache_k = (af_name, tag)
            if cache_k not in self._atlas_by_name:
                found = None
                for o in sprite_obj.assets_file.objects.values():
                    if o.type.name == "SpriteAtlas" and o.peek_name() == tag:
                        found = o
                        break
                self._atlas_by_name[cache_k] = found
            return self._atlas_by_name[cache_k]
        return None

    def _get_unflipped_texture(self, tex_pptr: Any, alpha_pptr: Any) -> Image.Image:
        tex_obj = self.resolve_pptr_obj(tex_pptr)
        if tex_obj is None:
            raise ValueError(f"Could not resolve Texture2D PPtr path_id={tex_pptr.path_id}")
        alpha_pid = alpha_pptr.path_id if alpha_pptr and alpha_pptr.path_id else 0
        key = (getattr(tex_obj.assets_file, "name", ""), tex_obj.path_id, alpha_pid)
        if key not in self._tex_cache:
            base = SpriteHelper.get_image_from_texture2d(tex_obj.read(), False)
            if alpha_pid:
                alpha_obj = self.resolve_pptr_obj(alpha_pptr)
                if alpha_obj is not None:
                    a_img = SpriteHelper.get_image_from_texture2d(alpha_obj.read(), False)
                    base = Image.merge("RGBA", (*base.split()[:3], a_img.split()[0]))
            self._tex_cache[key] = base
        return self._tex_cache[key]

    def get_sprite_image(self, sprite_obj: Any, restore_rect: bool = True) -> Image.Image:
        """Extract a Sprite as an RGBA PIL.Image, optionally restoring full m_Rect padding."""
        with self._lock:
            return self._get_sprite_image_locked(sprite_obj, restore_rect=restore_rect)

    def _get_sprite_image_locked(self, sprite_obj: Any, restore_rect: bool = True) -> Image.Image:
        cache_key = (getattr(sprite_obj.assets_file, "name", ""), sprite_obj.path_id, restore_rect)
        if cache_key in self._sprite_img_cache:
            return self._sprite_img_cache[cache_key]

        sp = sprite_obj.read()
        atlas_obj = self._find_atlas_for_sprite(sprite_obj, sp)
        if atlas_obj is not None:
            rd_map = self._get_atlas_rd_map(atlas_obj)
            sad = rd_map.get(sp.m_RenderDataKey)
            if sad is None:
                sad = sp.m_RD
        else:
            sad = sp.m_RD

        settings = SpriteHelper.SpriteSettings(sad.settingsRaw)
        if settings.packingMode == SpritePackingMode.kSPMTight:
            # Delegate tight mesh sprites to UnityPy's full mesh renderer
            cropped = sp.image.convert("RGBA")
        else:
            tr = sad.textureRect
            orig = self._get_unflipped_texture(sad.texture, getattr(sad, "alphaTexture", None))
            x0 = int(round(tr.x))
            y0 = int(round(tr.y))
            x1 = int(round(tr.x + tr.width))
            y1 = int(round(tr.y + tr.height))
            cropped = orig.crop((x0, y0, x1, y1)).convert("RGBA")

            if settings.packed == 1:
                rot = settings.packingRotation
                if rot == SpritePackingRotation.kSPRFlipHorizontal:
                    cropped = cropped.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                elif rot == SpritePackingRotation.kSPRFlipVertical:
                    cropped = cropped.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
                elif rot == SpritePackingRotation.kSPRRotate180:
                    cropped = cropped.transpose(Image.Transpose.ROTATE_180)
                elif rot == SpritePackingRotation.kSPRRotate90:
                    cropped = cropped.transpose(Image.Transpose.ROTATE_270)

            cropped = cropped.transpose(Image.Transpose.FLIP_TOP_BOTTOM)

        if not restore_rect:
            self._sprite_img_cache[cache_key] = cropped
            return cropped

        # Restore original m_Rect canvas using textureRectOffset (Unity bottom-left origin -> PIL top-left)
        rect_w = max(1, int(round(sp.m_Rect.width)))
        rect_h = max(1, int(round(sp.m_Rect.height)))
        cw, ch = cropped.size
        off = getattr(sad, "textureRectOffset", None)
        ox = float(off.x) if off is not None else 0.0
        oy = float(off.y) if off is not None else 0.0

        if cw == rect_w and ch == rect_h and abs(ox) < 0.5 and abs(oy) < 0.5:
            self._sprite_img_cache[cache_key] = cropped
            return cropped

        paste_x = int(round(ox))
        paste_y = int(round(rect_h - oy - ch))
        # Ensure canvas fits the cropped region even on edge rounding
        canvas_w = max(rect_w, paste_x + cw)
        canvas_h = max(rect_h, paste_y + ch)
        if paste_x < 0:
            canvas_w = max(canvas_w, cw)
            paste_x = 0
        if paste_y < 0:
            canvas_h = max(canvas_h, ch)
            paste_y = 0

        canvas = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        canvas.paste(cropped, (paste_x, paste_y))
        self._sprite_img_cache[cache_key] = canvas
        return canvas
