"""
Step: layouts (Phase 3). Replaces the simple reframe when a spec has a "layout".

A layout = a background + slots (app/render/layouts.json). Each slot is a box on the output canvas,
filled by a REGION of the source (a box the user drags on the source player):

    source (after hide areas) --split--> crop region -> scale to the slot -> overlay on the background

  cover slot : region is scaled to fill the slot; any extra is cut from the middle (nothing stretched)
  fit slot   : the whole region is fitted inside the slot (blur_back / original)
  pip slot   : the facecam bubble in a corner, round or rounded via an alpha mask

The background is made FROM the source stream (blurred, or shrunk + painted black), never from a
`color=` source, so frame rate and timing always match the video.
The browser preview (static/js/layouts.js) uses the same rectangles.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .core import MATHS, ClipError, clamp, even
from .graph import Graph

DATA = json.loads((Path(__file__).with_name("layouts.json")).read_text(encoding="utf-8"))
LAYOUTS: dict[str, dict] = {l["id"]: l for l in DATA["layouts"]}


@dataclass
class LayoutOptions:
    id: str
    split: Optional[float] = None
    regions: dict[str, tuple[float, float, float, float]] = field(default_factory=dict)  # slot -> x, y, w, h of source
    divider_color: Optional[str] = None     # None = no line between bands
    divider_width: float = 0                # px at full output size
    background: Optional[str] = None        # blur | black (None = the layout's default)
    pip_corner: Optional[str] = None
    pip_size: Optional[float] = None        # bubble width, fraction of the output width
    pip_shape: Optional[str] = None         # circle | rounded | rect


# ------------------------------------------------------------------ geometry

def _v(value, S: float) -> float:
    """A slot coordinate: a number, or "S" / "1-S" (the split)."""
    if isinstance(value, (int, float)):
        return float(value)
    return {"S": S, "1-S": 1 - S}[value]


def split_of(lay: dict, split: Optional[float]) -> float:
    sp = lay.get("split")
    if not sp:
        return 0.0
    return clamp(split if split is not None else sp["default"], sp["min"], sp["max"])


def pip_settings(lay: dict, o: LayoutOptions) -> tuple[str, float, str]:
    p = lay["pip"]
    return (o.pip_corner or p["corner"], clamp(o.pip_size or p["size"], p["size_min"], p["size_max"]),
            o.pip_shape or p["shape"])


def slot_rects(lay: dict, W: int, H: int, o: LayoutOptions) -> list[dict]:
    """Every slot as pixels on the output: {name, kind, x, y, w, h, fit, pip}. Even numbers, no gaps."""
    S = split_of(lay, o.split)
    rects = []
    for s in lay["slots"]:
        if s.get("pip"):
            corner, size, shape = pip_settings(lay, o)
            pw = max(2, even(size * W))
            ph = max(2, even(pw / DATA["pip_aspect"][shape]))
            m = even(lay["pip"]["margin"] * W)
            x = m if "left" in corner else W - pw - m
            y = m if "top" in corner else H - ph - m
            rects.append({"name": s["name"], "kind": s["kind"], "x": x, "y": y, "w": pw, "h": ph,
                          "fit": False, "pip": shape})
            continue
        x0, y0 = even(_v(s["x"], S) * W), even(_v(s["y"], S) * H)
        x1 = even((_v(s["x"], S) + _v(s["w"], S)) * W)
        y1 = even((_v(s["y"], S) + _v(s["h"], S)) * H)
        x1, y1 = min(x1, W), min(y1, H)
        rects.append({"name": s["name"], "kind": s["kind"], "x": x0, "y": y0,
                      "w": max(2, x1 - x0), "h": max(2, y1 - y0), "fit": bool(s.get("fit")), "pip": None})
    return rects


def default_region(rect: dict, iw: int, ih: int) -> tuple[float, float, float, float]:
    """The biggest centred box of the source with the slot's shape (a "cover" crop). Fit slots: everything."""
    if rect["fit"]:
        return (0.0, 0.0, 1.0, 1.0)
    want = rect["w"] / rect["h"]
    if iw / ih > want:             # source is wider: use full height
        w = ih * want / iw
        return ((1 - w) / 2, 0.0, w, 1.0)
    h = iw / want / ih
    return (0.0, (1 - h) / 2, 1.0, h)


def region_px(region: tuple[float, float, float, float], iw: int, ih: int) -> tuple[int, int, int, int]:
    """Region in source pixels: even numbers, inside the frame."""
    rx, ry, rw, rh = region
    x = max(0, min(even(rx * iw), even(iw - 2)))
    y = max(0, min(even(ry * ih), even(ih - 2)))
    w = max(2, min(even(rw * iw), even(iw - x)))
    h = max(2, min(even(rh * ih), even(ih - y)))
    return x, y, w, h


def fit_rect(cw: int, ch: int, rect: dict) -> tuple[int, int, int, int]:
    """A cw x ch picture fitted (not cropped) and centred inside the slot."""
    s = min(rect["w"] / cw, rect["h"] / ch)
    fw, fh = max(2, even(cw * s)), max(2, even(ch * s))
    return rect["x"] + even((rect["w"] - fw) / 2), rect["y"] + even((rect["h"] - fh) / 2), fw, fh


def dividers(rects: list[dict], H: int) -> list[int]:
    """y positions of the lines between bands (edges inside the canvas, bubbles ignored)."""
    ys = set()
    for r in rects:
        if r["pip"]:
            continue
        for y in (r["y"], r["y"] + r["h"]):
            if 0 < y < H:
                ys.add(y)
    return sorted(ys)


def render_mask(shape: str, w: int, h: int):
    """White shape on black (the bubble's alpha mask), drawn 4x and shrunk for smooth edges."""
    from PIL import Image, ImageDraw
    S = 4
    im = Image.new("L", (w * S, h * S), 0)
    d = ImageDraw.Draw(im)
    if shape == "circle":
        d.ellipse((0, 0, w * S - 1, h * S - 1), fill=255)
    else:
        d.rounded_rectangle((0, 0, w * S - 1, h * S - 1), radius=DATA["pip_rounded_radius"] * min(w, h) * S, fill=255)
    return im.resize((w, h), Image.LANCZOS)


# ------------------------------------------------------------------ filters

def layout_filters(g: Graph, src: str, o: LayoutOptions, iw: int, ih: int, W: int, H: int, k: float,
                   mask_inputs: dict[str, int]) -> str:
    """Add the layout filters. Returns the label of the finished W x H canvas ("base")."""
    lay = LAYOUTS.get(o.id)
    if not lay:
        raise ClipError(f"Unknown layout '{o.id}'")
    rects = slot_rects(lay, W, H, o)
    first = rects[0]
    # if the first slot fills the whole canvas, it IS the background (saves work)
    covers = not first["fit"] and not first["pip"] and (first["x"], first["y"], first["w"], first["h"]) == (0, 0, W, H)
    n = len(rects) + (0 if covers else 1)
    outs = [src] if n == 1 else g.add(src, f"split={n}", out=[f"ls{i}" for i in range(n)])
    if not isinstance(outs, list):
        outs = [outs]

    cur = None
    if not covers:
        bgsrc, bg = outs[-1], o.background or lay.get("background", "black")
        if bg == "blur":   # same look as the old "blur background" mode
            d = MATHS["blur_bg_downscale"]
            sw, sh = max(2, even(W / d)), max(2, even(H / d))
            cur = g.add(bgsrc, f"scale={sw}:{sh}:force_original_aspect_ratio=increase,crop={sw}:{sh},"
                               f"boxblur={MATHS['blur_bg_boxblur']},eq=brightness={MATHS['blur_bg_brightness']},"
                               f"scale={W}:{H},setsar=1", out="lbg")
        else:              # black: shrink the source to 2x2, paint it black, grow it to the canvas
            cur = g.add(bgsrc, f"scale=2:2,drawbox=x=0:y=0:w=iw:h=ih:color=black:t=fill,scale={W}:{H},setsar=1",
                        out="lbg")

    for i, r in enumerate(rects):
        reg = o.regions.get(r["name"]) or default_region(r, iw, ih)
        cx, cy, cw, ch = region_px(reg, iw, ih)
        if r["fit"]:
            fx, fy, fw, fh = fit_rect(cw, ch, r)
            chain = f"crop={cw}:{ch}:{cx}:{cy},scale={fw}:{fh},setsar=1"
            px, py = fx, fy
        else:
            chain = (f"crop={cw}:{ch}:{cx}:{cy},scale={r['w']}:{r['h']}:force_original_aspect_ratio=increase,"
                     f"crop={r['w']}:{r['h']},setsar=1")
            px, py = r["x"], r["y"]
        lbl = g.add(outs[i], chain, out=f"slot{i}")
        if r["pip"] in ("circle", "rounded") and r["name"] in mask_inputs:
            g.add(f"{mask_inputs[r['name']]}:v", f"format=gray,scale={r['w']}:{r['h']}", out=f"mask{i}")
            lbl = g.add([lbl, f"mask{i}"], "alphamerge", out=f"slotm{i}")
        if cur is None:            # first slot = the canvas
            cur = lbl
        else:
            cur = g.add([cur, lbl], f"overlay={px}:{py}", out=f"lo{i}")

    if o.divider_color and o.divider_width > 0:
        lw = max(1, round(o.divider_width * k))
        color = "0x" + o.divider_color.lstrip("#")
        boxes = ",".join(f"drawbox=x=0:y={max(0, y - lw // 2)}:w={W}:h={lw}:color={color}:t=fill"
                         for y in dividers(rects, H))
        if boxes:
            cur = g.add(cur, boxes, out="ldiv")
    return g.add(cur, "null", out="base")
