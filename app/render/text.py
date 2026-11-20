"""
Step: text layers, burned in with libass (FFmpeg's `ass` filter). libass shapes Hindi correctly.

How a text block is placed (the browser preview uses exactly the same maths):

    block (x, y, w, h)  = the whole thing incl. the box padding, fractions of the output
    S     = font size in px            pad   = box padding (0 without a box)
    pitch = line_height * S            top   = block top + pad
    line i is centred vertically at  top + i * pitch + (asc + desc) * S / 2
    and anchored left / centre / right at  block left + pad  /  block centre  /  block right - pad

Each line is its own ASS event with \an4/\an5/\an6 + \pos, so line spacing and wrapping are
exactly what the browser measured. ASS font size = S * ratio  (ratio from fonts.json), because
libass sizes a font by ascent + descent while CSS sizes it by 1 em.

Animations (in / out, ~0.3 s): fade = \fad, pop = \t(\fscx\fscy), slide up = \move.
The background box is a rounded-rectangle PNG (same renderer as shape layers) that fades.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from ..config import CONSTANTS
from .core import Layer, TextItem
from .graph import Graph
from .layers import enable, render_shape

T = CONSTANTS["text"]


# ------------------------------------------------------------------ small helpers

def ass_color(hex_color: str, opacity: float = 1.0) -> str:
    """'#ff8800' -> '&H000088FF'  (ASS is &HAABBGGRR, alpha 00 = opaque)."""
    c = hex_color.lstrip("#")
    alpha = int(round((1 - opacity) * 255))
    return f"&H{alpha:02X}{c[4:6]}{c[2:4]}{c[0:2]}".upper()


def ass_time(sec: float) -> str:
    """12.345 -> '0:00:12.35'  (centiseconds)."""
    cs = int(round(max(0.0, sec) * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


WORD_JOINER = "⁠"   # invisible; stops "\N", "\h" … from being read as ASS codes


def ass_escape(text: str) -> str:
    """Text is shown as typed: { } start override codes in ASS, and \\N \\n \\h are line codes."""
    return text.replace("\\", "\\" + WORD_JOINER).replace("{", "\\{").replace("}", "\\}")


def filter_path(path: str, cwd: Optional[str]) -> str:
    """
    A path for inside a filter. Relative with / when it is inside cwd (the project root),
    which avoids Windows "C:" escaping problems. Otherwise the absolute path, escaped.
    """
    p = Path(path).resolve()
    if cwd:
        try:
            return p.relative_to(Path(cwd).resolve()).as_posix()
        except ValueError:
            pass
    s = p.as_posix()
    if "'" in s:
        raise ValueError(f"Path not usable in a filter: {s}")
    return "'" + s.replace(":", "\\:") + "'"


# ------------------------------------------------------------------ geometry

def text_geometry(t: TextItem, W: int, H: int, k: float = 1.0) -> dict:
    """Pixel positions of the block, the box and every line. k = draft scale (1 = full size)."""
    S = t.size * k
    pad = (t.box_padding * k) if t.box_color else 0.0
    bx, by, bw, bh = t.x * W, t.y * H, t.w * W, t.h * H
    pitch = t.line_height * S
    top = by + pad
    ax = {"left": bx + pad, "center": bx + bw / 2, "right": bx + bw - pad}[t.align]
    an = {"left": 4, "center": 5, "right": 6}[t.align]
    lines = [(ax, top + i * pitch + (t.asc + t.desc) * S / 2) for i in range(len(t.lines))]
    return {"S": S, "pad": pad, "box": (bx, by, bw, bh), "an": an, "lines": lines}


# ------------------------------------------------------------------ ASS file

def anim_parts(a: float, b: float, anim_in: str, anim_out: str) -> tuple[float, list[tuple[float, float, Optional[str]]]]:
    """Split [a, b] into (in, middle, out) parts. Returns (anim duration, [(start, end, 'in'|None|'out')])."""
    n = (anim_in != "none") + (anim_out != "none")
    d = min(T["anim_seconds"], (b - a) / (n + 1)) if n else 0.0
    parts = []
    s, e = a + (d if anim_in != "none" else 0), b - (d if anim_out != "none" else 0)
    if anim_in != "none":
        parts.append((a, a + d, "in"))
    if e > s:
        parts.append((s, e, None))
    if anim_out != "none":
        parts.append((b - d, b, "out"))
    return d, parts


def _tags(kind: Optional[str], anim: str, x: float, y: float, d_ms: int, dy: float, an: int) -> str:
    pos = f"\\an{an}\\pos({x:.1f},{y:.1f})"
    if kind is None or anim == "none":
        return pos
    big = int(round(T["pop_overshoot"] * 100))
    if kind == "in":
        if anim == "fade":
            return pos + f"\\fad({d_ms},0)"
        if anim == "pop":
            m = int(d_ms * 0.7)
            return pos + f"\\fscx0\\fscy0\\t(0,{m},\\fscx{big}\\fscy{big})\\t({m},{d_ms},\\fscx100\\fscy100)"
        return f"\\an{an}\\move({x:.1f},{y + dy:.1f},{x:.1f},{y:.1f},0,{d_ms})\\fad({d_ms},0)"   # slide up
    if anim == "fade":
        return pos + f"\\fad(0,{d_ms})"
    if anim == "pop":
        return pos + f"\\t(0,{d_ms},\\fscx0\\fscy0)"
    return f"\\an{an}\\move({x:.1f},{y:.1f},{x:.1f},{y - dy:.1f},0,{d_ms})\\fad(0,{d_ms})"     # slide up out


def build_ass(t: TextItem, W: int, H: int, k: float, window: tuple[float, float], clip_dur: float) -> str:
    """The whole .ass file for one text block (shown from window[0] to window[1], clip seconds)."""
    geo = text_geometry(t, W, H, k)
    S = geo["S"]
    shadow = t.shadow_color is not None
    style = ",".join(str(v) for v in [
        "T", t.family, f"{S * t.ratio:.2f}",
        ass_color(t.color), ass_color(t.color), ass_color(t.outline_color),
        ass_color(t.shadow_color or "#000000", t.shadow_opacity if shadow else 0),
        0, 0, 0, 0, 100, 100, f"{t.letter_spacing * k:.2f}", 0, 1,
        f"{t.outline_width * k:.2f}", f"{(t.shadow_distance * k) if shadow else 0:.2f}",
        5, 0, 0, 0, 1,
    ])
    a, b = window
    d, parts = anim_parts(a, b, t.anim_in, t.anim_out)
    d_ms = int(round(d * 1000))
    dy = T["slide_distance"] * H
    events = []
    for (x, y), line in zip(geo["lines"], t.lines):
        if not line.strip():
            continue
        for s, e, kind in parts:
            anim = t.anim_in if kind == "in" else t.anim_out if kind == "out" else "none"
            end = clip_dur + 1 if e >= clip_dur - 1e-6 else e     # keep showing until the very end
            events.append(f"Dialogue: 0,{ass_time(s)},{ass_time(end)},T,,0,0,0,,"
                          f"{{{_tags(kind, anim, x, y, d_ms, dy, geo['an'])}}}{ass_escape(line)}")
    return "\n".join([
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}",
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "YCbCr Matrix: None", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
        "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
        "MarginL, MarginR, MarginV, Encoding",
        f"Style: {style}", "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *events, "",
    ])


# ------------------------------------------------------------------ box behind the text

def render_text_box(t: TextItem, W: int, H: int, k: float):
    """The background box as a transparent PNG image (rounded rectangle)."""
    bx, by, bw, bh = text_geometry(t, W, H, k)["box"]
    shape = Layer(type="shape", shape="rounded", x=0, y=0, w=1, h=1, fill=t.box_color,
                  opacity=t.box_opacity, radius=t.box_radius)
    return render_shape(shape, max(1, round(bw)), max(1, round(bh)))


def box_animated(t: TextItem) -> bool:
    return bool(t.box_color) and (t.anim_in != "none" or t.anim_out != "none")


def text_filters(g: Graph, cur: str, items: list[tuple[TextItem, tuple[float, float]]],
                 box_inputs: dict[int, int], ass_files: list[str], W: int, H: int, k: float,
                 fontsdir: str, cwd: Optional[str]) -> str:
    """
    For each text (bottom to top): its box (overlay, fades with the text) then its letters (ass filter).
    box_inputs: text index -> ffmpeg input index of its box PNG.
    """
    for i, (t, (a, b)) in enumerate(items):
        if i in box_inputs:
            bx, by, _, _ = text_geometry(t, W, H, k)["box"]
            chain = "format=rgba"
            if box_animated(t):
                d, _ = anim_parts(a, b, t.anim_in, t.anim_out)
                if t.anim_in != "none":
                    chain += f",fade=t=in:st={a:.3f}:d={d:.3f}:alpha=1"
                if t.anim_out != "none":
                    chain += f",fade=t=out:st={b - d:.3f}:d={d:.3f}:alpha=1"
            g.add(f"{box_inputs[i]}:v", chain, out=f"tb{i}")
            cur = g.add([cur, f"tb{i}"], f"overlay={round(bx)}:{round(by)}{enable((a, b))}", out=f"v_tb{i}")
        cur = g.add(cur, f"ass=filename={filter_path(ass_files[i], cwd)}:fontsdir={filter_path(fontsdir, cwd)}",
                    out=f"v_tx{i}")
    return cur


def write_text_files(items: list[tuple[TextItem, tuple[float, float]]], W: int, H: int, k: float,
                     clip_dur: float, work_dir: str, stem: str) -> tuple[list[str], dict[int, str]]:
    """Write text_<i>.ass for every text and box_<i>.png for texts with a box."""
    os.makedirs(work_dir, exist_ok=True)
    ass_files, boxes = [], {}
    for i, (t, window) in enumerate(items):
        path = os.path.join(work_dir, f"{stem}_text_{i}.ass")
        Path(path).write_text(build_ass(t, W, H, k, window, clip_dur), encoding="utf-8")
        ass_files.append(path)
        if t.box_color:
            png = os.path.join(work_dir, f"{stem}_textbox_{i}.png")
            render_text_box(t, W, H, k).save(png)
            boxes[i] = png
    return ass_files, boxes
