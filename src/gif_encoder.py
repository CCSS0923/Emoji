"""High-quality transparent animated GIF encoder for cel-shaded / anime emojis."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

import numpy as np
from PIL import Image


def _rgba_to_paletted_frame(
    rgba_img: Image.Image,
    alpha_threshold: int = 96,
) -> Image.Image:
    """Convert an RGBA image into a 256-color paletted ('P') image with index 255 transparent."""
    rgba = rgba_img.convert("RGBA")
    arr = np.asarray(rgba, dtype=np.uint8)
    alpha = arr[:, :, 3]
    trans_mask = alpha < alpha_threshold

    # If the entire frame is transparent, return an empty transparent paletted frame
    if bool(np.all(trans_mask)):
        p = Image.new("P", rgba.size, 255)
        palette = [0] * (256 * 3)
        p.putpalette(palette)
        p.info["transparency"] = 255
        p.info["disposal"] = 2
        return p

    # Quantize RGB using only opaque pixels so transparent black doesn't pollute the palette
    rgb_arr = arr[:, :, :3].copy()
    opaque_pixels = rgb_arr[~trans_mask]
    # Fill transparent pixels with the median opaque color before quantizing so MEDIANCUT stays pure
    fill_rgb = np.median(opaque_pixels, axis=0).astype(np.uint8)
    rgb_arr[trans_mask] = fill_rgb

    rgb_img = Image.fromarray(rgb_arr, mode="RGB")
    q_img = rgb_img.quantize(
        colors=255,
        method=Image.Quantize.MEDIANCUT,
        dither=Image.Dither.NONE,
    )

    q_arr = np.asarray(q_img, dtype=np.uint8).copy()
    q_arr[trans_mask] = 255

    raw_pal = q_img.getpalette() or [0] * (256 * 3)
    if len(raw_pal) < 256 * 3:
        raw_pal = raw_pal + [0] * (256 * 3 - len(raw_pal))
    # Reserve index 255 as dedicated transparent index
    raw_pal[255 * 3 : 255 * 3 + 3] = [0, 0, 0]

    out = Image.fromarray(q_arr, mode="P")
    out.putpalette(raw_pal[: 256 * 3])
    out.info["transparency"] = 255
    out.info["disposal"] = 2
    return out


def encode_transparent_gif(
    frames: Sequence[Image.Image],
    out_path: Path,
    fps: int = 25,
    alpha_threshold: int = 96,
    trim_empty_edges: bool = False,
) -> tuple[int, int, int]:
    """Encode RGBA PIL frames into a clean transparent looping GIF.

    Returns (width, height, merged_frame_count).
    """
    if not frames:
        raise ValueError("Cannot encode GIF from empty frame list")

    frame_delay_ms = max(20, int(round(1000.0 / max(1, fps) / 10.0) * 10))

    # Optional uniform union-bbox trim across all frames
    work_frames = list(frames)

    # Drop leading 100%-transparent frames (if non-empty frames exist later) so frame 0 isn't blank
    first_non_empty = 0
    for idx, im in enumerate(work_frames):
        alpha_arr = np.asarray(im.convert("RGBA"), dtype=np.uint8)[:, :, 3]
        if bool(np.any(alpha_arr >= alpha_threshold)):
            first_non_empty = idx
            break
    if 0 < first_non_empty < len(work_frames):
        work_frames = work_frames[first_non_empty:]

    if trim_empty_edges:
        w, h = work_frames[0].size
        min_x, min_y, max_x, max_y = w, h, 0, 0
        for im in work_frames:
            bbox = im.getbbox()
            if bbox:
                min_x = min(min_x, bbox[0])
                min_y = min(min_y, bbox[1])
                max_x = max(max_x, bbox[2])
                max_y = max(max_y, bbox[3])
        if max_x > min_x and max_y > min_y:
            work_frames = [im.crop((min_x, min_y, max_x, max_y)) for im in work_frames]

    # Deduplicate consecutive identical frames by combining their durations
    pal_frames: list[Image.Image] = []
    durations: list[int] = []
    prev_bytes: bytes | None = None

    for im in work_frames:
        pf = _rgba_to_paletted_frame(im, alpha_threshold=alpha_threshold)
        cur_bytes = pf.tobytes()
        if prev_bytes is not None and cur_bytes == prev_bytes and durations:
            durations[-1] += frame_delay_ms
        else:
            pal_frames.append(pf)
            durations.append(frame_delay_ms)
            prev_bytes = cur_bytes

    out_path.parent.mkdir(parents=True, exist_ok=True)
    pal_frames[0].save(
        out_path,
        format="GIF",
        save_all=True,
        append_images=pal_frames[1:],
        duration=durations,
        loop=0,
        disposal=2,
        transparency=255,
        optimize=False,
    )
    return (pal_frames[0].width, pal_frames[0].height, len(pal_frames))
