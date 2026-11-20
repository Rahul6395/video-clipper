"""
Step: reframe the (already hidden) source video onto the output canvas.

    cover -> scale up until the canvas is filled, cut the extra (crop_pos picks which part)
    fit   -> scale down until it fits, black bars around
    blur  -> fit on top of a blurred, zoomed copy of itself
    original format -> just scale to the (even) source size
"""

from __future__ import annotations

from .core import MATHS, MODES, ClipError, clamp, even
from .graph import Graph


def reframe(g: Graph, src: str, fmt: str, mode: str, crop_pos: float, W: int, H: int,
            out: str = "base") -> str:
    """Add the reframe filters. Returns the label of the W x H base video."""
    if mode not in MODES:
        raise ClipError(f"Unknown mode '{mode}'")
    p = round(clamp(crop_pos, 0, 1), 3)

    if fmt == "original":
        return g.add(src, f"scale={W}:{H},setsar=1", out=out)
    if mode == "cover":
        return g.add(src, f"scale={W}:{H}:force_original_aspect_ratio=increase,"
                          f"crop={W}:{H}:(iw-ow)*{p}:(ih-oh)*{p},setsar=1", out=out)
    if mode == "fit":
        return g.add(src, f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
                          f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1", out=out)

    # blur: blur a tiny copy (fast), stretch it to the canvas, put the full video on top
    k = MATHS["blur_bg_downscale"]
    sw, sh = max(2, even(W / k)), max(2, even(H / k))
    g.add(src, "split=2", out=["bgsrc", "fgsrc"])
    g.add("bgsrc", f"scale={sw}:{sh}:force_original_aspect_ratio=increase,crop={sw}:{sh},"
                   f"boxblur={MATHS['blur_bg_boxblur']},eq=brightness={MATHS['blur_bg_brightness']},"
                   f"scale={W}:{H},setsar=1", out="bg")
    g.add("fgsrc", f"scale={W}:{H}:force_original_aspect_ratio=decrease,setsar=1", out="fg")
    return g.add(["bg", "fg"], "overlay=(W-w)/2:(H-h)/2", out=out)
