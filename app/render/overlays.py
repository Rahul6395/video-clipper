"""
Step: the frame (full-size PNG with a transparent middle) and the logo (always on top).
"""

from __future__ import annotations

from .core import LOGO_POSITIONS, MATHS, ClipError, clamp, even
from .graph import Graph


def frame_filters(g: Graph, cur: str, frame_idx: int, W: int, H: int) -> str:
    """Stretch the frame PNG over the whole video."""
    g.add(f"{frame_idx}:v", f"scale={W}:{H},format=rgba", out="frm")
    return g.add([cur, "frm"], "overlay=0:0", out="v_frm")


def logo_filters(g: Graph, cur: str, logo_idx: int, W: int, H: int,
                 pos: str, size: float, opacity: float) -> str:
    """Small logo in a corner (or centre), size = fraction of the video width."""
    if pos not in LOGO_POSITIONS:
        raise ClipError(f"Unknown logo position '{pos}'")
    lw = max(2, even(W * clamp(size, MATHS["logo_size_min"], 1)))
    op = round(clamp(opacity, 0, 1), 3)
    m = even(W * MATHS["logo_margin"])  # margin from the edges
    xy = {
        "top-left": f"{m}:{m}",
        "top-right": f"W-w-{m}:{m}",
        "bottom-left": f"{m}:H-h-{m}",
        "bottom-right": f"W-w-{m}:H-h-{m}",
        "center": "(W-w)/2:(H-h)/2",
    }[pos]
    g.add(f"{logo_idx}:v", f"scale={lw}:-1,format=rgba,colorchannelmixer=aa={op}", out="lg")
    return g.add([cur, "lg"], f"overlay={xy}", out="v_logo")
