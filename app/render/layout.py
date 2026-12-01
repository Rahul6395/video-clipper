"""
Step: layouts (Phase 3). Replaces the simple reframe when a spec has a "layout".

A layout = a background + slots (app/render/layouts.json). Each slot is a box on the output canvas,
filled by a REGION of the source (a box the user drags on the source player):

    source (after hide areas) --split--> crop region -> scale to the slot -> overlay on the background

  cover slot : region is scaled to fill the slot; any extra is cut from the middle (nothing stretched)
  fit slot   : the whole region is fitted inside the slot (blur_back / original)
  pip slot   : the facecam bubble in a corner, round or rounded via an alpha mask

  swap         : the layout upside down (facecam band <-> game band). The split is always the FACECAM
                 band height, so swapping only moves the bands, it never changes their sizes.
  fit_facecam  : "Fit band to webcam": the split is set so the FACECAM band has the same shape as the
                 FACECAM region (clamped to the layout's range), so nothing of the webcam is cut.
                 The FACECAM region can be any shape; without fit it is cover-cropped into its band.
  blur_overlap : if the GAME region also shows the small webcam (it overlaps the FACECAM region), that
                 part is blurred INSIDE the game slot only. The facecam slot is not touched.

The background is made FROM the source stream (blurred, or shrunk + painted black), never from a
`color=` source, so frame rate and timing always match the video.
The browser preview (static/js/layouts.js) uses the same rectangles.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Optional

from .core import MATHS, ClipError, clamp, even
from .graph import Graph
from .layers import blur_radius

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
    swap: bool = False                      # bands upside down (only layouts with "swap": true)
    blur_overlap: bool = False              # blur the webcam where it shows inside the game slot
    fit_facecam: bool = False               # split = the facecam region's shape ("Fit band to webcam")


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


def fit_split(lay: dict, region: tuple[float, float, float, float], iw: int, ih: int, W: int, H: int) -> Optional[float]:
    """
    The split that gives the FACECAM band the same shape as the region (w/h in source pixels),
    clamped to the layout's range. None if the layout has no split or no facecam band.
    The facecam band is (slot width x W) by (S x H), so  S = slot width * W / (ratio * H).
    Example: a 428x260 webcam in a 1080x1920 output -> 1080 / (1.646 * 1920) = 0.342.
    """
    sp = lay.get("split")
    cam = next((sl for sl in lay["slots"] if sl["kind"] == "facecam" and not sl.get("pip")), None)
    if not sp or not cam or cam.get("h") != "S":
        return None
    _, _, cw, ch = region_px(region, iw, ih)
    return clamp(_v(cam["w"], 0) * W / (cw / ch * H), sp["min"], sp["max"])


def resolve_fit(lay: dict, o: LayoutOptions, iw: int, ih: int, W: int, H: int) -> LayoutOptions:
    """With fit_facecam: the same options with the split worked out from the facecam region."""
    if not o.fit_facecam or "facecam" not in o.regions:
        return o
    S = fit_split(lay, o.regions["facecam"], iw, ih, W, H)
    return o if S is None else replace(o, split=S)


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
        fy0, fy1 = _v(s["y"], S), _v(s["y"], S) + _v(s["h"], S)
        if o.swap and lay.get("swap"):      # upside down: the band at the top goes to the bottom
            fy0, fy1 = 1 - fy1, 1 - fy0
        x0, y0 = even(_v(s["x"], S) * W), even(fy0 * H)
        x1 = even((_v(s["x"], S) + _v(s["w"], S)) * W)
        y1 = even(fy1 * H)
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


def overlap_px(game: tuple[int, int, int, int], cam: tuple[int, int, int, int]) -> Optional[tuple[int, int, int, int]]:
    """
    The part of the FACECAM region that is also inside the GAME region, in source pixels, as
    x, y, w, h RELATIVE to the game region's top-left corner (even numbers). None = no real overlap.
    """
    gx, gy, gw, gh = game
    cx, cy, cw, ch = cam
    x0, y0 = max(gx, cx), max(gy, cy)
    x1, y1 = min(gx + gw, cx + cw), min(gy + gh, cy + ch)
    x0, y0 = even(x0 - gx), even(y0 - gy)
    x1, y1 = min(even(x1 - gx + 1), gw), min(even(y1 - gy + 1), gh)   # round the far edge up (cover it all)
    if x1 - x0 < 8 or y1 - y0 < 8:      # too small to matter (and boxblur needs some room)
        return None
    return x0, y0, x1 - x0, y1 - y0


def overlap_regions(lay: dict, rects: list[dict], o: LayoutOptions, iw: int, ih: int) -> dict[str, tuple]:
    """game slot name -> its overlap box with the facecam region (only when blur_overlap is on)."""
    if not o.blur_overlap:
        return {}
    cams = [r for r in rects if r["kind"] == "facecam"]
    if not cams:
        return {}
    cam = region_px(o.regions.get(cams[0]["name"]) or default_region(cams[0], iw, ih), iw, ih)
    out = {}
    for r in rects:
        if r["kind"] == "game":
            game = region_px(o.regions.get(r["name"]) or default_region(r, iw, ih), iw, ih)
            ov = overlap_px(game, cam)
            if ov:
                out[r["name"]] = ov
    return out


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
    overlaps = overlap_regions(lay, rects, o, iw, ih)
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
        slot_in = outs[i]
        if r["name"] in overlaps:
            # blur the webcam inside THIS slot only: crop the game region, cut the overlap out of it,
            # blur it, put it back at the same place. Then scale as usual. Other slots get their own
            # copy of the source (split above), so the facecam band stays sharp.
            ox, oy, ow, oh = overlaps[r["name"]]
            lr, cr = blur_radius(ow, oh)
            g.add(slot_in, f"crop={cw}:{ch}:{cx}:{cy},split=2", out=[f"ob{i}m", f"ob{i}c"])
            g.add(f"ob{i}c", f"crop={ow}:{oh}:{ox}:{oy},boxblur={lr}:2:{cr}:2", out=f"ob{i}b")
            slot_in = g.add([f"ob{i}m", f"ob{i}b"], f"overlay={ox}:{oy}", out=f"ob{i}")
            crop = ""                         # already cropped
        else:
            crop = f"crop={cw}:{ch}:{cx}:{cy},"
        if r["fit"]:
            fx, fy, fw, fh = fit_rect(cw, ch, r)
            chain = f"{crop}scale={fw}:{fh},setsar=1"
            px, py = fx, fy
        else:
            chain = (f"{crop}scale={r['w']}:{r['h']}:force_original_aspect_ratio=increase,"
                     f"crop={r['w']}:{r['h']},setsar=1")
            px, py = r["x"], r["y"]
        lbl = g.add(slot_in, chain, out=f"slot{i}")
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
