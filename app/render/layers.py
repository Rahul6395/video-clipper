"""
Step: layers.
  - hide areas: blur / pixelate / solid / remove parts of the SOURCE video (before reframing)
  - shapes + images: transparent PNGs (drawn with Pillow) overlaid on the OUTPUT canvas
"""

from __future__ import annotations

import json
import math
import os
import re
from typing import Any, Mapping, Optional

from .core import (HIDE_EFFECTS, LAYER_TYPES, MATHS, MAX_BORDER_PX, MAX_LAYERS, SHAPES,
                   ClipError, Layer, even)
from .graph import Graph

_COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}")   # used with fullmatch, so "#fff\n" is rejected too


# ------------------------------------------------------------------ parse (old /api/clip + CLI)

def _num(d: dict, key: str, lo: float, hi: float, where: str, default: Any = "required") -> Any:
    """Read one number from a layer dict and check its range."""
    if key not in d or d[key] is None:
        if default == "required":
            raise ClipError(f"{where}: '{key}' is required")
        return default
    v = d[key]
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ClipError(f"{where}: '{key}' must be a number")
    if not lo <= v <= hi:
        raise ClipError(f"{where}: '{key}' must be between {lo} and {hi} (got {v})")
    return float(v)


def _color(d: dict, key: str, where: str, default: Any = "required") -> Any:
    v = d.get(key)
    if v is None:
        if default == "required":
            raise ClipError(f"{where}: '{key}' is required")
        return default
    if not isinstance(v, str) or not _COLOR_RE.fullmatch(v):
        raise ClipError(f"{where}: '{key}' must be a colour like #ff0000")
    return v.lower()


def parse_layers(data: Any, images: Mapping[str, str] | None = None) -> list[Layer]:
    """
    Turn the layers JSON (a string, or an already-parsed list) into Layer objects.
    `images` maps an image reference (e.g. "layer_image_0") to a file path.
    Raises ClipError with a clear message for anything wrong.
    Used by the old /api/clip form and the CLI. The new /api/render uses spec.py (Pydantic).
    """
    images = images or {}
    if data is None or data == "":
        return []
    if isinstance(data, (str, bytes)):
        try:
            data = json.loads(data)
        except json.JSONDecodeError as e:
            raise ClipError(f"layers is not valid JSON: {e.msg}") from e
    if not isinstance(data, list):
        raise ClipError("layers must be a JSON array")
    if len(data) > MAX_LAYERS:
        raise ClipError(f"Too many layers: {len(data)} (max {MAX_LAYERS})")

    out: list[Layer] = []
    for i, d in enumerate(data, 1):
        where = f"Layer {i}"
        if not isinstance(d, dict):
            raise ClipError(f"{where}: must be an object")
        t = d.get("type")
        if t not in LAYER_TYPES:
            raise ClipError(f"{where}: unknown type {t!r} (use {', '.join(LAYER_TYPES)})")
        where = f"Layer {i} ({t})"

        # box: top-left corner + size, all fractions 0-1, and it must stay inside the frame
        x = _num(d, "x", 0, 1, where)
        y = _num(d, "y", 0, 1, where)
        w = _num(d, "w", 0.01, 1, where)
        h = _num(d, "h", 0.01, 1, where)
        if x + w > 1.001 or y + h > 1.001:
            raise ClipError(f"{where}: the box goes outside the frame (x + w and y + h must be <= 1)")

        # optional time range in source seconds
        t_from = _num(d, "from", 0, 1e6, where, default=None)
        t_to = _num(d, "to", 0, 1e6, where, default=None)
        if t_from is not None and t_to is not None and t_to <= t_from:
            raise ClipError(f"{where}: 'to' must be greater than 'from'")

        layer = Layer(type=t, x=x, y=y, w=w, h=h, start=t_from, end=t_to)

        if t == "hide":
            eff = d.get("effect", "blur")
            if eff not in HIDE_EFFECTS:
                raise ClipError(f"{where}: unknown effect {eff!r} (use {', '.join(HIDE_EFFECTS)})")
            layer.effect = eff
            if eff == "solid":
                layer.fill = _color(d, "fill", where, default="#000000")
                layer.opacity = _num(d, "opacity", 0, 1, where, default=1.0)

        elif t == "shape":
            shp = d.get("shape", "rect")
            if shp not in SHAPES:
                raise ClipError(f"{where}: unknown shape {shp!r} (use {', '.join(SHAPES)})")
            layer.shape = shp
            layer.fill = _color(d, "fill", where, default="#000000")
            layer.opacity = _num(d, "opacity", 0, 1, where, default=1.0)
            layer.radius = _num(d, "radius", 0, 1, where, default=0.2)
            layer.border = _color(d, "border", where, default=None)
            layer.border_width = int(round(_num(d, "border_width", 0, MAX_BORDER_PX, where, default=0)))

        else:  # image
            ref = d.get("image")
            if not isinstance(ref, str) or not ref:
                raise ClipError(f"{where}: 'image' is required (e.g. \"layer_image_0\")")
            if ref not in images:
                raise ClipError(f"{where}: image file '{ref}' is missing (not uploaded / not found)")
            layer.image_path = str(images[ref])
            layer.opacity = _num(d, "opacity", 0, 1, where, default=1.0)

        out.append(layer)
    return out


# ------------------------------------------------------------------ time ranges

def layer_window(layer: Layer, clip_start: float, clip_dur: float) -> tuple[bool, Optional[tuple[float, float]]]:
    """
    Convert a layer's source-video time range to clip time (t - start).
    Returns (visible, window):
      (False, None)  -> the layer is completely outside the clip, skip it
      (True, None)   -> shown for the whole clip
      (True, (a, b)) -> shown while a <= t <= b (clip seconds)
    """
    if layer.start is None and layer.end is None:
        return True, None
    a = 0.0 if layer.start is None else layer.start - clip_start
    b = clip_dur if layer.end is None else layer.end - clip_start
    if b <= 0 or a >= clip_dur:
        return False, None
    a, b = max(0.0, a), min(clip_dur, b)
    if a <= 0 and b >= clip_dur:
        return True, None          # covers the whole clip anyway
    return True, (round(a, 3), round(b, 3))


def enable(window: Optional[tuple[float, float]]) -> str:
    """Timeline option for a filter. Quotes protect the comma inside between()."""
    return "" if window is None else f":enable='between(t,{window[0]:.3f},{window[1]:.3f})'"


# ------------------------------------------------------------------ hide areas (source)

def hide_box(layer: Layer, iw: int, ih: int) -> tuple[int, int, int, int]:
    """Hide-area box in SOURCE pixels (x, y, w, h). Even numbers keep yuv420p crops clean."""
    x = max(0, min(even(layer.x * iw), even(iw - 2)))
    y = max(0, min(even(layer.y * ih), even(ih - 2)))
    w = max(2, min(even(layer.w * iw), even(iw - x)))
    h = max(2, min(even(layer.h * ih), even(ih - y)))
    return x, y, w, h


def blur_radius(w: int, h: int) -> tuple[int, int]:
    """
    boxblur radius for a w x h region: (luma, chroma).
    ffmpeg needs luma <= min(w,h)/2 and chroma <= chroma-plane-size/2, so keep both well inside.
    """
    luma = min(min(w, h) // 4, MATHS["hide_blur_max_radius"])
    return luma, luma // 2


def hide_filters(g: Graph, layers: list[tuple[Layer, Optional[tuple[float, float]]]],
                 iw: int, ih: int, src: str) -> str:
    """Add the filters that hide areas of the source video. Returns the label of the result."""
    cur = src
    div = MATHS["pixelate_block_div"]
    for i, (layer, window) in enumerate(layers):
        x, y, w, h = hide_box(layer, iw, ih)
        en = enable(window)
        out = f"h{i}"
        if layer.effect == "blur":
            # cut the region out, blur it, put it back on top
            lr, cr = blur_radius(w, h)
            g.add(cur, "split=2", out=[f"h{i}m", f"h{i}c"])
            g.add(f"h{i}c", f"crop={w}:{h}:{x}:{y},boxblur={lr}:2:{cr}:2", out=f"h{i}b")
            g.add([f"h{i}m", f"h{i}b"], f"overlay={x}:{y}{en}", out=out)
        elif layer.effect == "pixelate":
            # shrink to ~1/16 and grow back with nearest-neighbour -> big square blocks.
            # (not the pixelize filter: it does not exist in FFmpeg 5.1)
            sw, sh = max(1, w // div), max(1, h // div)
            g.add(cur, "split=2", out=[f"h{i}m", f"h{i}c"])
            g.add(f"h{i}c", f"crop={w}:{h}:{x}:{y},scale={sw}:{sh}:flags=neighbor,"
                            f"scale={w}:{h}:flags=neighbor", out=f"h{i}b")
            g.add([f"h{i}m", f"h{i}b"], f"overlay={x}:{y}{en}", out=out)
        elif layer.effect == "solid":
            color = "0x" + layer.fill.lstrip("#") + f"@{round(layer.opacity, 3)}"
            g.add(cur, f"drawbox=x={x}:y={y}:w={w}:h={h}:color={color}:t=fill{en}", out=out)
        else:  # remove
            # delogo fills the box from the pixels around it. The box must be at least
            # 1px inside the frame, otherwise delogo fails.
            dx, dy = max(1, x), max(1, y)
            dw = max(1, min(w - (dx - x), iw - 1 - dx))
            dh = max(1, min(h - (dy - y), ih - 1 - dy))
            g.add(cur, f"delogo=x={dx}:y={dy}:w={dw}:h={dh}{en}", out=out)
        cur = out
    return cur


# ------------------------------------------------------------------ shapes + images (output)

def _rgba(hex_color: str, opacity: float = 1.0) -> tuple[int, int, int, int]:
    c = hex_color.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), int(round(opacity * 255))


def layer_pixel_box(layer: Layer, W: int, H: int) -> tuple[int, int, int, int]:
    """Output-canvas box in pixels (x, y, w, h). The browser preview uses the same rounding."""
    px, py = round(layer.x * W), round(layer.y * H)
    pw, ph = max(1, round(layer.w * W)), max(1, round(layer.h * H))
    return px, py, pw, ph


def render_shape(layer: Layer, pw: int, ph: int, scale: float = 1.0):
    """
    Draw a shape as a transparent image of exactly pw x ph pixels (Pillow).
    Drawn 4x bigger and shrunk, so the edges are smooth.
    The border is drawn INSIDE the box and is always fully opaque.
    scale: < 1 for draft quality, so the border keeps the same look on a smaller canvas.
    """
    from PIL import Image, ImageDraw

    S = 4
    big = Image.new("RGBA", (pw * S, ph * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    fill = _rgba(layer.fill, layer.opacity)
    bw = min(round(layer.border_width * scale), min(pw, ph) // 2) if layer.border else 0
    outline = _rgba(layer.border) if bw else None
    box = (0, 0, pw * S - 1, ph * S - 1)
    if layer.shape == "ellipse":
        d.ellipse(box, fill=fill, outline=outline, width=bw * S)
    elif layer.shape == "rounded":
        r = layer.radius * min(pw, ph) / 2 * S
        d.rounded_rectangle(box, radius=r, fill=fill, outline=outline, width=bw * S)
    else:
        d.rectangle(box, fill=fill, outline=outline, width=bw * S)
    return big.resize((pw, ph), Image.LANCZOS)


def render_image(layer: Layer, pw: int, ph: int):
    """
    Load an image layer (PNG/JPG/WEBP), fix phone EXIF rotation, stretch it to the box
    and apply the opacity. Saving it as a clean RGBA PNG means ffmpeg never has to deal
    with CMYK JPEGs, animated WEBPs or EXIF rotation.
    """
    from PIL import Image, ImageOps

    try:
        with Image.open(layer.image_path) as im:
            im = ImageOps.exif_transpose(im).convert("RGBA")
    except Exception as e:
        raise ClipError(f"Could not read image layer '{os.path.basename(layer.image_path or '')}'") from e
    im = im.resize((pw, ph), Image.LANCZOS)
    if layer.opacity < 1:
        alpha = im.getchannel("A").point(lambda a: int(round(a * layer.opacity)))
        im.putalpha(alpha)
    return im


def render_layer_assets(layers: list[Layer], W: int, H: int, work_dir: str,
                        stem: str = "layer", scale: float = 1.0) -> list[str]:
    """
    Write one PNG per shape/image layer (in the given order). Returns their paths.
    An animated overlay is used as it is (ffmpeg scales and loops it), so its own file is returned.
    """
    os.makedirs(work_dir, exist_ok=True)
    paths = []
    for i, layer in enumerate(layers):
        if layer.animated:
            paths.append(str(layer.image_path))
            continue
        _, _, pw, ph = layer_pixel_box(layer, W, H)
        im = render_shape(layer, pw, ph, scale) if layer.type == "shape" else render_image(layer, pw, ph)
        path = os.path.join(work_dir, f"{stem}_{i}.png")
        im.save(path)
        paths.append(path)
    return paths


def top_layer_filters(g: Graph, layers: list[tuple[Layer, Optional[tuple[float, float]]]],
                      inputs: list[int], W: int, H: int, cur: str) -> str:
    """Overlay the shape/image PNG inputs on the canvas, bottom to top. Returns the new label."""
    for i, ((layer, window), idx) in enumerate(zip(layers, inputs)):
        px, py, pw, ph = layer_pixel_box(layer, W, H)
        if layer.animated:
            # animated PNG: scale it to the box, apply the opacity, and start its loop when the
            # layer appears (so a 3-2-1 countdown starts at "3")
            a = window[0] if window else 0.0
            chain = f"scale={pw}:{ph},format=rgba"
            if layer.opacity < 1:
                chain += f",colorchannelmixer=aa={round(layer.opacity, 3)}"
            g.add(f"{idx}:v", chain + f",setpts=PTS-STARTPTS+{a:.3f}/TB", out=f"ly{i}")
        else:
            g.add(f"{idx}:v", "format=rgba", out=f"ly{i}")
        cur = g.add([cur, f"ly{i}"], f"overlay={px}:{py}{enable(window)}", out=f"v_ly{i}")
    return cur
