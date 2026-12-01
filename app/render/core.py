"""
Basic building blocks shared by every render step:
errors, the option dataclasses, constants, probe() and run_ffmpeg().
"""

from __future__ import annotations

import json
import subprocess
import threading
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Callable, Optional

from ..config import CONSTANTS

# ---- constants, all read from constants.json (the browser preview uses the same file)
FORMATS: dict[str, Optional[tuple[int, int]]] = {
    k: (tuple(v["size"]) if v["size"] else None) for k, v in CONSTANTS["formats"].items()
}
MODES = tuple(CONSTANTS["modes"])
LOGO_POSITIONS = tuple(CONSTANTS["logo_positions"])
QUALITY = CONSTANTS["quality"]
MATHS = CONSTANTS["maths"]

MAX_LAYERS = CONSTANTS["layers"]["max_layers"]
LAYER_TYPES = tuple(CONSTANTS["layers"]["types"])
HIDE_EFFECTS = tuple(CONSTANTS["layers"]["hide_effects"])
SHAPES = tuple(CONSTANTS["layers"]["shapes"])
MAX_BORDER_PX = CONSTANTS["layers"]["max_border_px"]


class ClipError(Exception):
    """Raised for bad input (wrong times, unreadable video) or an ffmpeg failure."""


@dataclass
class VideoInfo:
    width: int
    height: int
    duration: float
    has_audio: bool
    fps: float = 0.0


@dataclass
class Layer:
    """
    One layer. Position and size are fractions 0-1:
      - "hide"  layers: fractions of the SOURCE video frame
      - "shape" / "image" layers: fractions of the OUTPUT canvas
    start/end ("from"/"to" in JSON) are SOURCE-video seconds. None = whole clip.
    """
    type: str                       # hide | shape | image
    x: float
    y: float
    w: float
    h: float
    start: Optional[float] = None
    end: Optional[float] = None
    effect: str = "blur"            # hide:  blur | pixelate | solid | remove
    shape: str = "rect"             # shape: rect | rounded | ellipse
    fill: str = "#000000"           # shape fill, or the colour of a "solid" hide area
    opacity: float = 1.0            # shape fill / solid box / image opacity
    radius: float = 0.2             # rounded corners: fraction of HALF the shorter side
    border: Optional[str] = None    # shape border colour (None = no border)
    border_width: int = 0           # border width in OUTPUT pixels (at full quality size)
    image_path: Optional[str] = None  # image layers: file on disk
    animated: bool = False            # an animated PNG (overlay): ffmpeg loops it instead of a still


@dataclass
class TextItem:
    """
    One text block, burned in with libass. The browser already broke it into `lines`
    (with the same font), so the preview and the export break lines in the same places.
    Pixel values are for the FULL-size output; draft quality scales them.
    x, y, w, h = the whole block incl. the box padding, as fractions of the output canvas.
    """
    lines: list[str]
    font_id: str
    family: str                     # font family name inside the .ttf (e.g. "vcf-anton")
    ratio: float                    # (winAscent + winDescent) / unitsPerEm  -> ASS size = px * ratio
    asc: float                      # winAscent / unitsPerEm
    desc: float                     # winDescent / unitsPerEm
    size: float                     # CSS-style font size in px
    x: float
    y: float
    w: float
    h: float
    color: str = "#ffffff"
    outline_color: str = "#000000"
    outline_width: float = 0
    shadow_color: Optional[str] = None   # None = no shadow
    shadow_opacity: float = 0.6
    shadow_distance: float = 6
    align: str = "center"           # left | center | right
    letter_spacing: float = 0
    line_height: float = 1.1        # line distance = line_height * size
    box_color: Optional[str] = None # None = no background box
    box_opacity: float = 0.6
    box_padding: float = 24
    box_radius: float = 0.3
    start: Optional[float] = None   # source seconds
    end: Optional[float] = None
    anim_in: str = "none"           # none | fade | pop | slide
    anim_out: str = "none"


@dataclass
class ClipOptions:
    """Everything the renderer needs, with real file paths (the API works with ids)."""
    start: float
    end: float
    format: str = "portrait"
    mode: str = "cover"
    crop_pos: float = 0.5          # 0 = left/top, 0.5 = center, 1 = right/bottom (cover mode)
    logo_path: Optional[str] = None
    logo_pos: str = "top-right"
    logo_size: float = 0.18        # logo width as a fraction of video width
    logo_opacity: float = 1.0
    frame_path: Optional[str] = None
    mute: bool = False
    crf: int = 23                  # quality: lower = better + bigger file (18-28 is normal)
    preset: str = "veryfast"
    layers: list[Layer] = field(default_factory=list)  # in order bottom -> top
    texts: list[TextItem] = field(default_factory=list)  # drawn above the logo, bottom -> top
    layout: Optional[Any] = None   # layout.LayoutOptions; None = the old format/mode reframe
    captions: Optional[Any] = None # captions.CaptionsItem, burned in above everything
    max_short_side: Optional[int] = None  # e.g. 720 for draft quality (None = full size)
    cover_path: Optional[str] = None      # a thumbnail shown BEFORE the clip (the "cover" frame); None = off
    cover_seconds: float = 0.1            # how long the cover is shown (the clip gets this much longer)


# ----------------------------------------------------------------------- helpers

def even(n: float) -> int:
    n = int(round(n))
    return n - (n % 2)


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(v)))


def full_output_size(fmt: str, info: VideoInfo) -> tuple[int, int]:
    """Output canvas size before any quality downscale."""
    if fmt not in FORMATS:
        raise ClipError(f"Unknown format '{fmt}'")
    size = FORMATS[fmt]
    return (even(info.width), even(info.height)) if size is None else size


def output_size(fmt: str, info: VideoInfo, max_short_side: Optional[int] = None) -> tuple[int, int]:
    """Output canvas size, made smaller for draft quality (shorter side <= max_short_side)."""
    W, H = full_output_size(fmt, info)
    if max_short_side and min(W, H) > max_short_side:
        k = max_short_side / min(W, H)
        W, H = max(2, even(W * k)), max(2, even(H * k))
    return W, H


# ------------------------------------------------------------------------- probe

def _fps(stream: dict) -> float:
    for key in ("avg_frame_rate", "r_frame_rate"):
        try:
            f = Fraction(stream.get(key, "0/0"))
            if f > 0:
                return round(float(f), 3)
        except (ValueError, ZeroDivisionError):
            pass
    return 0.0


def probe(path: str) -> VideoInfo:
    """Read width/height/duration/fps/audio with ffprobe. Handles phone videos with rotation metadata."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", path],
            capture_output=True, text=True, check=True, timeout=60,
        ).stdout
        data = json.loads(out)
    except (subprocess.CalledProcessError, json.JSONDecodeError, subprocess.TimeoutExpired) as e:
        raise ClipError("Could not read this video file") from e

    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if not video:
        raise ClipError("No video stream found in the file")

    w, h = int(video["width"]), int(video["height"])

    # Phones store portrait video as landscape + a 90° rotation flag. ffmpeg auto-rotates
    # while decoding, so we swap width/height to match what ffmpeg will actually see.
    rotation = 0
    for sd in video.get("side_data_list", []) or []:
        if "rotation" in sd:
            rotation = int(float(sd["rotation"]))
    if not rotation and "rotate" in video.get("tags", {}):
        rotation = int(video["tags"]["rotate"])
    if abs(rotation) % 180 == 90:
        w, h = h, w

    duration = float(data.get("format", {}).get("duration") or video.get("duration") or 0)
    if duration <= 0:
        raise ClipError("Could not detect the video length")

    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    return VideoInfo(width=w, height=h, duration=duration, has_audio=has_audio, fps=_fps(video))


# --------------------------------------------------------------------------- run

def run_ffmpeg(cmd: list[str], duration: float,
               on_progress: Optional[Callable[[float], None]] = None,
               cwd: Optional[str] = None) -> None:
    """
    Run ffmpeg, calling on_progress(0..1) as it encodes. Raises ClipError on failure.
    cwd: the server passes the project root, so relative paths inside filters
    (like ass=storage/jobs/<id>/subs.ass in later phases) work on Windows too.
    """
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, bufsize=1, cwd=cwd)
    err_lines: list[str] = []
    drain = threading.Thread(target=lambda: err_lines.extend(proc.stderr), daemon=True)
    drain.start()

    for line in proc.stdout:  # "-progress pipe:1" prints key=value lines
        key, _, val = line.strip().partition("=")
        if key in ("out_time_us", "out_time_ms") and val.isdigit() and on_progress:
            on_progress(min(0.99, int(val) / 1_000_000 / duration))
    proc.wait()
    drain.join(timeout=5)

    if proc.returncode != 0:
        msg = "".join(err_lines[-10:]).strip() or f"ffmpeg exited with code {proc.returncode}"
        raise ClipError(msg)
    if on_progress:
        on_progress(1.0)
