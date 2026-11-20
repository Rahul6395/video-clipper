"""
Step: captions, burned in with libass (one .ass file for all captions).

The browser groups the words into chunks and breaks each chunk into lines with the real font
(like text layers), and sends them with every word's time. Here we only place and time them:

  mode "highlight" (Bold Pop): one event per word – the whole chunk is shown, the current word in the
                               active colour (optionally popping / bouncing)
  mode "karaoke"             : one event per line with \\kf tags – each word fills with colour as it is said
  mode "plain"   (Minimal)   : one event per line, no highlight
  box                        : BorderStyle 3 = libass draws a box behind each line (Boxed preset)

Block placement (same maths as the preview): the block of lines is centred on (W/2, y*H);
line i is centred at  top + i * pitch + (asc + desc) * S / 2,  pitch = line_height * S.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .text import ass_color, ass_escape, ass_time


@dataclass
class CapWord:
    text: str
    start: float      # SOURCE seconds
    end: float


@dataclass
class CapChunk:
    start: float
    end: float
    lines: list[list[CapWord]]


@dataclass
class CaptionsItem:
    family: str
    ratio: float
    asc: float
    desc: float
    size: float                       # px at full output size
    chunks: list[CapChunk] = field(default_factory=list)
    color: str = "#ffffff"
    active_color: str = "#ffd400"
    outline_color: str = "#000000"
    outline_width: float = 6
    shadow_color: Optional[str] = None
    shadow_opacity: float = 0.6
    shadow_distance: float = 4
    box_color: Optional[str] = None   # Boxed preset
    box_opacity: float = 0.75
    box_padding: float = 12
    mode: str = "highlight"           # highlight | karaoke | plain
    anim: str = "none"                # none | pop | bounce (the active word, highlight mode)
    y: float = 0.75                   # vertical centre of the block, fraction of the output height
    line_height: float = 1.15


def _anim_tags(anim: str) -> str:
    if anim == "pop":
        return "\\fscx100\\fscy100\\t(0,90,\\fscx118\\fscy118)\\t(90,180,\\fscx100\\fscy100)"
    if anim == "bounce":
        return "\\fscx100\\fscy100\\t(0,80,\\fscx90\\fscy122)\\t(80,170,\\fscx106\\fscy94)\\t(170,240,\\fscx100\\fscy100)"
    return ""


def line_centres(c: CaptionsItem, n: int, W: int, H: int, k: float) -> list[tuple[float, float]]:
    S = c.size * k
    pitch = c.line_height * S
    block = (n - 1) * pitch + (c.asc + c.desc) * S
    top = c.y * H - block / 2
    return [(W / 2, top + i * pitch + (c.asc + c.desc) * S / 2) for i in range(n)]


def build_captions_ass(c: CaptionsItem, W: int, H: int, k: float, clip_start: float, clip_dur: float) -> str:
    S = c.size * k
    boxed = c.box_color is not None
    shadow = c.shadow_color is not None and not boxed
    karaoke = c.mode == "karaoke"
    # karaoke: \kf fills from SecondaryColour (not said yet) to PrimaryColour (said)
    primary = ass_color(c.active_color if karaoke else c.color)
    secondary = ass_color(c.color if karaoke else c.active_color)
    outline = ass_color(c.box_color, c.box_opacity) if boxed else ass_color(c.outline_color)
    style = ",".join(str(v) for v in [
        "C", c.family, f"{S * c.ratio:.2f}", primary, secondary, outline,
        ass_color(c.shadow_color or "#000000", c.shadow_opacity if shadow else 0),
        0, 0, 0, 0, 100, 100, 0, 0, 3 if boxed else 1,
        f"{(c.box_padding if boxed else c.outline_width) * k:.2f}", f"{(c.shadow_distance * k) if shadow else 0:.2f}",
        5, 0, 0, 0, 1,
    ])
    active = ass_color(c.active_color)
    events = []
    for ch in c.chunks:
        a, b = ch.start - clip_start, ch.end - clip_start
        if b <= 0 or a >= clip_dur or not ch.lines:
            continue
        a, b = max(0.0, a), min(clip_dur, b)
        end_t = clip_dur + 1 if b >= clip_dur - 1e-6 else b
        pos = line_centres(c, len(ch.lines), W, H, k)

        def ev(s, e, i, text):
            if e - s >= 0.01:
                events.append(f"Dialogue: 0,{ass_time(s)},{ass_time(e)},C,,0,0,0,,"
                              f"{{\\an5\\pos({pos[i][0]:.1f},{pos[i][1]:.1f})}}{text}")

        if c.mode == "plain":
            for i, line in enumerate(ch.lines):
                ev(a, end_t, i, ass_escape(" ".join(w.text for w in line)))
        elif karaoke:
            for i, line in enumerate(ch.lines):
                cursor, parts = a, []
                for w in line:
                    ws, we = max(a, w.start - clip_start), max(a, w.end - clip_start)
                    gap = int(round((ws - cursor) * 100))
                    if gap > 0:
                        parts.append(f"{{\\k{gap}}}")
                    parts.append(f"{{\\kf{max(1, int(round((we - ws) * 100)))}}}{ass_escape(w.text)} ")
                    cursor = max(cursor, we)
                ev(a, end_t, i, "".join(parts).rstrip())
        else:   # highlight: the chunk, with the word being said in the active colour
            flat = [(li, wi, w) for li, line in enumerate(ch.lines) for wi, w in enumerate(line)]
            starts = [max(a, min(b, w.start - clip_start)) for _, _, w in flat]
            segments = []
            if starts and starts[0] > a + 0.01:
                segments.append((a, starts[0], None))          # before the first word: no highlight
            for j in range(len(flat)):
                s = starts[j]
                e = starts[j + 1] if j + 1 < len(flat) else end_t
                segments.append((s, e, j))
            for s, e, j in segments:
                for i, line in enumerate(ch.lines):
                    words = []
                    for wi, w in enumerate(line):
                        t = ass_escape(w.text)
                        if j is not None and flat[j][0] == i and flat[j][1] == wi:
                            t = f"{{\\c{active}{_anim_tags(c.anim)}}}{t}{{\\r}}"
                        words.append(t)
                    ev(s, e, i, " ".join(words))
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
