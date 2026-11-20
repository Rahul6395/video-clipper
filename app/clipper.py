"""
Video clipping engine (FFmpeg).

Does all of this in ONE ffmpeg pass:
  1. Trim        -> keep only start..end seconds
  2. Hide areas  -> blur / pixelate / solid box / remove (delogo) parts of the ORIGINAL video
  3. Reframe     -> portrait 9:16 / square 1:1 / landscape 16:9 / original
                    using  cover (crop to fill) | blur (fit + blurred background) | fit (black bars)
  4. Layers      -> shapes and images placed on the output canvas (bottom to top)
  5. Frame       -> PNG with a transparent middle, stretched over the whole video
  6. Logo        -> small image in a corner, with size + opacity (always on top)

Can be used from Python (see jobs.py / main.py) or from the command line:

    python -m app.clipper input.mp4 out.mp4 --start 5 --end 20 --format portrait --mode blur --logo logo.png
    python -m app.clipper input.mp4 out.mp4 --start 5 --end 20 --layers layers.json
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

# Output canvas sizes (width, height). "original" keeps the source size.
FORMATS = {
    "portrait": (1080, 1920),   # 9:16  Reels / Shorts / TikTok
    "square": (1080, 1080),     # 1:1   Instagram feed
    "landscape": (1920, 1080),  # 16:9  YouTube
    "original": None,
}
MODES = ("cover", "blur", "fit")
LOGO_POSITIONS = ("top-left", "top-right", "bottom-left", "bottom-right", "center")

# Layers
MAX_LAYERS = 15
LAYER_TYPES = ("hide", "shape", "image")
HIDE_EFFECTS = ("blur", "pixelate", "solid", "remove")
SHAPES = ("rect", "rounded", "ellipse")
MAX_BORDER_PX = 50
_COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}")   # used with fullmatch, so "#fff\n" is rejected too


class ClipError(Exception):
    """Raised for bad input (wrong times, unreadable video) or an ffmpeg failure."""


@dataclass
class Layer:
    """
    One layer. Position and size are fractions 0-1:
      - "hide"  layers: fractions of the SOURCE video frame
      - "shape" / "image" layers: fractions of the OUTPUT canvas
    start/end ("from"/"to" in the JSON) are SOURCE-video seconds. None = whole clip.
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
    border_width: int = 0           # border width in OUTPUT pixels
    image_path: Optional[str] = None  # image layers: file on disk


@dataclass
class VideoInfo:
    width: int
    height: int
    duration: float
    has_audio: bool


@dataclass
class ClipOptions:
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


# -------------------------------------------------------------------- parse layers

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
    Unknown extra keys (like "name" or "id" from the UI) are ignored.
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


def _enable(window: Optional[tuple[float, float]]) -> str:
    """Timeline option for a filter. Quotes protect the comma inside between()."""
    return "" if window is None else f":enable='between(t,{window[0]:.3f},{window[1]:.3f})'"


# ---------------------------------------------------------- render layer images

def _rgba(hex_color: str, opacity: float = 1.0) -> tuple[int, int, int, int]:
    c = hex_color.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), int(round(opacity * 255))


def layer_pixel_box(layer: Layer, W: int, H: int) -> tuple[int, int, int, int]:
    """Output-canvas box in pixels (x, y, w, h). The browser preview uses the same rounding."""
    px, py = round(layer.x * W), round(layer.y * H)
    pw, ph = max(1, round(layer.w * W)), max(1, round(layer.h * H))
    return px, py, pw, ph


def render_shape(layer: Layer, pw: int, ph: int):
    """
    Draw a shape as a transparent PNG image of exactly pw x ph pixels (Pillow).
    Drawn 4x bigger and shrunk, so the edges are smooth.
    The border is drawn INSIDE the box and is always fully opaque.
    """
    from PIL import Image, ImageDraw

    S = 4
    big = Image.new("RGBA", (pw * S, ph * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    fill = _rgba(layer.fill, layer.opacity)
    bw = min(layer.border_width, min(pw, ph) // 2) if layer.border else 0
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


def render_layer_assets(layers: list[Layer], W: int, H: int, work_dir: str, stem: str = "layer") -> list[str]:
    """Write one PNG per shape/image layer (in the given order). Returns their paths."""
    os.makedirs(work_dir, exist_ok=True)
    paths = []
    for i, layer in enumerate(layers):
        _, _, pw, ph = layer_pixel_box(layer, W, H)
        im = render_shape(layer, pw, ph) if layer.type == "shape" else render_image(layer, pw, ph)
        path = os.path.join(work_dir, f"{stem}_{i}.png")
        im.save(path)
        paths.append(path)
    return paths


# --------------------------------------------------------------------------- probe

def probe(path: str) -> VideoInfo:
    """Read width/height/duration/audio with ffprobe. Handles phone videos with rotation metadata."""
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
    return VideoInfo(width=w, height=h, duration=duration, has_audio=has_audio)


# ------------------------------------------------------------------- build command

def _even(n: float) -> int:
    n = int(round(n))
    return n - (n % 2)


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(v)))


def output_size(fmt: str, info: VideoInfo) -> tuple[int, int]:
    if fmt not in FORMATS:
        raise ClipError(f"Unknown format '{fmt}'")
    size = FORMATS[fmt]
    return (_even(info.width), _even(info.height)) if size is None else size


def hide_box(layer: Layer, iw: int, ih: int) -> tuple[int, int, int, int]:
    """Hide-area box in SOURCE pixels (x, y, w, h). Even numbers keep yuv420p crops clean."""
    x = max(0, min(_even(layer.x * iw), _even(iw - 2)))
    y = max(0, min(_even(layer.y * ih), _even(ih - 2)))
    w = max(2, min(_even(layer.w * iw), _even(iw - x)))
    h = max(2, min(_even(layer.h * ih), _even(ih - y)))
    return x, y, w, h


def blur_radius(w: int, h: int) -> tuple[int, int]:
    """
    boxblur radius for a w x h region: (luma, chroma).
    ffmpeg needs luma <= min(w,h)/2 and chroma <= chroma-plane-size/2, so keep both well inside.
    """
    luma = min(min(w, h) // 4, 40)
    return luma, luma // 2


def _hide_filters(layers: list[tuple[Layer, Optional[tuple[float, float]]]],
                  iw: int, ih: int, src: str) -> tuple[list[str], str]:
    """
    Filters that hide areas of the source video (before reframing).
    Returns (filter list, label of the result).
    """
    g: list[str] = []
    cur = src
    for i, (layer, window) in enumerate(layers):
        x, y, w, h = hide_box(layer, iw, ih)
        en = _enable(window)
        out = f"h{i}"
        if layer.effect == "blur":
            # cut the region out, blur it, put it back on top
            lr, cr = blur_radius(w, h)
            g.append(f"[{cur}]split=2[h{i}m][h{i}c]")
            g.append(f"[h{i}c]crop={w}:{h}:{x}:{y},boxblur={lr}:2:{cr}:2[h{i}b]")
            g.append(f"[h{i}m][h{i}b]overlay={x}:{y}{en}[{out}]")
        elif layer.effect == "pixelate":
            # shrink to ~1/16 and grow back with nearest-neighbour -> big square blocks.
            # (not the pixelize filter: it does not exist in FFmpeg 5.1)
            sw, sh = max(1, w // 16), max(1, h // 16)
            g.append(f"[{cur}]split=2[h{i}m][h{i}c]")
            g.append(f"[h{i}c]crop={w}:{h}:{x}:{y},scale={sw}:{sh}:flags=neighbor,"
                     f"scale={w}:{h}:flags=neighbor[h{i}b]")
            g.append(f"[h{i}m][h{i}b]overlay={x}:{y}{en}[{out}]")
        elif layer.effect == "solid":
            color = "0x" + layer.fill.lstrip("#") + f"@{round(layer.opacity, 3)}"
            g.append(f"[{cur}]drawbox=x={x}:y={y}:w={w}:h={h}:color={color}:t=fill{en}[{out}]")
        else:  # remove
            # delogo fills the box from the pixels around it. The box must be at least
            # 1px inside the frame, otherwise delogo fails.
            dx, dy = max(1, x), max(1, y)
            dw = max(1, min(w - (dx - x), iw - 1 - dx))
            dh = max(1, min(h - (dy - y), ih - 1 - dy))
            g.append(f"[{cur}]delogo=x={dx}:y={dy}:w={dw}:h={dh}{en}[{out}]")
        cur = out
    return g, cur


def build_command(src: str, dst: str, o: ClipOptions, info: VideoInfo,
                  work_dir: Optional[str] = None) -> tuple[list[str], float]:
    """
    Return (ffmpeg argument list, clip duration). Arguments are a list -> no shell injection.
    Shape/image layers are first drawn as PNG files into work_dir (default: next to dst).
    """
    if o.mode not in MODES:
        raise ClipError(f"Unknown mode '{o.mode}'")
    if o.logo_path and o.logo_pos not in LOGO_POSITIONS:
        raise ClipError(f"Unknown logo position '{o.logo_pos}'")

    start = _clamp(o.start, 0, info.duration)
    end = _clamp(o.end, 0, info.duration)
    if end - start < 0.1:
        raise ClipError("End time must be after start time (min 0.1 s)")
    dur = round(end - start, 3)

    W, H = output_size(o.format, info)
    p = round(_clamp(o.crop_pos, 0, 1), 3)

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", src]

    next_input = 1
    frame_idx = logo_idx = None
    if o.frame_path:
        cmd += ["-i", o.frame_path]
        frame_idx, next_input = next_input, next_input + 1
    if o.logo_path:
        cmd += ["-i", o.logo_path]
        logo_idx, next_input = next_input, next_input + 1

    # Layers: keep only the ones that are visible inside the clip, with their clip-time window
    hide_layers, top_layers = [], []
    for layer in o.layers:
        visible, window = layer_window(layer, start, dur)
        if visible:
            (hide_layers if layer.type == "hide" else top_layers).append((layer, window))

    # shapes/images become PNG files, each one an extra input
    top_inputs: list[int] = []
    if top_layers:
        stem = Path(dst).stem + "_layer"
        pngs = render_layer_assets([lay for lay, _ in top_layers], W, H,
                                   work_dir or os.path.dirname(os.path.abspath(dst)), stem)
        for png in pngs:
            cmd += ["-i", png]
            top_inputs.append(next_input)
            next_input += 1

    # ---- 1. hide areas on the SOURCE video (so they follow the content when reframing)
    g: list[str] = []
    hide_g, srcv = _hide_filters(hide_layers, info.width, info.height, "0:v")
    g += hide_g

    # ---- 2. base video on the output canvas
    if o.format == "original":
        g.append(f"[{srcv}]scale={W}:{H},setsar=1[base]")
    elif o.mode == "cover":
        # scale up until the canvas is filled, then cut the extra (crop_pos picks which part)
        g.append(f"[{srcv}]scale={W}:{H}:force_original_aspect_ratio=increase,"
                 f"crop={W}:{H}:(iw-ow)*{p}:(ih-oh)*{p},setsar=1[base]")
    elif o.mode == "fit":
        g.append(f"[{srcv}]scale={W}:{H}:force_original_aspect_ratio=decrease,"
                 f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1[base]")
    else:  # blur
        # blur a tiny copy (fast), stretch it to the canvas, put the full video on top
        sw, sh = max(2, _even(W / 8)), max(2, _even(H / 8))
        g.append(f"[{srcv}]split=2[bgsrc][fgsrc]")
        g.append(f"[bgsrc]scale={sw}:{sh}:force_original_aspect_ratio=increase,crop={sw}:{sh},"
                 f"boxblur=8:2,eq=brightness=-0.06,scale={W}:{H},setsar=1[bg]")
        g.append(f"[fgsrc]scale={W}:{H}:force_original_aspect_ratio=decrease,setsar=1[fg]")
        g.append(f"[bg][fg]overlay=(W-w)/2:(H-h)/2[base]")
    cur = "base"

    # ---- 3. shape / image layers, bottom to top
    for i, ((layer, window), idx) in enumerate(zip(top_layers, top_inputs)):
        px, py, _, _ = layer_pixel_box(layer, W, H)
        g.append(f"[{idx}:v]format=rgba[ly{i}]")
        g.append(f"[{cur}][ly{i}]overlay={px}:{py}{_enable(window)}[v_ly{i}]")
        cur = f"v_ly{i}"

    # ---- 4. frame (full-size PNG, transparent centre) – drawn above the video
    if frame_idx is not None:
        g.append(f"[{frame_idx}:v]scale={W}:{H},format=rgba[frm]")
        g.append(f"[{cur}][frm]overlay=0:0[v_frm]")
        cur = "v_frm"

    # ---- 5. logo – drawn on top of everything
    if logo_idx is not None:
        lw = max(2, _even(W * _clamp(o.logo_size, 0.02, 1)))
        op = round(_clamp(o.logo_opacity, 0, 1), 3)
        m = _even(W * 0.04)  # margin from the edges
        xy = {
            "top-left": f"{m}:{m}",
            "top-right": f"W-w-{m}:{m}",
            "bottom-left": f"{m}:H-h-{m}",
            "bottom-right": f"W-w-{m}:H-h-{m}",
            "center": "(W-w)/2:(H-h)/2",
        }[o.logo_pos]
        g.append(f"[{logo_idx}:v]scale={lw}:-1,format=rgba,colorchannelmixer=aa={op}[lg]")
        g.append(f"[{cur}][lg]overlay={xy}[v_logo]")
        cur = "v_logo"

    g.append(f"[{cur}]format=yuv420p[vout]")

    cmd += ["-filter_complex", ";".join(g), "-map", "[vout]"]
    if info.has_audio and not o.mute:
        cmd += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "128k"]
    else:
        cmd += ["-an"]
    cmd += ["-c:v", "libx264", "-preset", o.preset, "-crf", str(int(o.crf)),
            "-movflags", "+faststart", "-t", f"{dur:.3f}",
            "-progress", "pipe:1", "-nostats", dst]
    return cmd, dur


# ---------------------------------------------------------------------------- run

def run_ffmpeg(cmd: list[str], duration: float,
               on_progress: Optional[Callable[[float], None]] = None) -> None:
    """Run ffmpeg, calling on_progress(0..1) as it encodes. Raises ClipError on failure."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, bufsize=1)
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


def make_clip(src: str, dst: str, opts: ClipOptions,
              on_progress: Optional[Callable[[float], None]] = None) -> VideoInfo:
    """Probe + build + run. Returns the source video's info."""
    info = probe(src)
    # layer PNGs go in a temporary folder that is deleted afterwards
    with tempfile.TemporaryDirectory(prefix="clip_layers_") as tmp:
        cmd, dur = build_command(src, dst, opts, info, work_dir=tmp)
        run_ffmpeg(cmd, dur, on_progress)
    return info


def load_layers_file(path: str) -> list[Layer]:
    """
    Read layers from a JSON file (for the CLI). Same format as the API, except that an
    image layer's "image" is a file path (relative paths are relative to the JSON file).
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise ClipError(f"Could not read layers file: {e}") from e
    images = {}
    if isinstance(data, list):
        for d in data:
            ref = d.get("image") if isinstance(d, dict) else None
            if isinstance(ref, str) and ref:
                p = Path(ref) if Path(ref).is_absolute() else Path(path).parent / ref
                if p.is_file():
                    images[ref] = str(p)
    return parse_layers(data, images)


# ---------------------------------------------------------------------------- CLI

if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Trim + reframe + logo/frame a video")
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--start", type=float, required=True)
    ap.add_argument("--end", type=float, required=True)
    ap.add_argument("--format", default="portrait", choices=list(FORMATS))
    ap.add_argument("--mode", default="cover", choices=MODES)
    ap.add_argument("--crop-pos", type=float, default=0.5)
    ap.add_argument("--logo")
    ap.add_argument("--logo-pos", default="top-right", choices=LOGO_POSITIONS)
    ap.add_argument("--logo-size", type=float, default=0.18)
    ap.add_argument("--logo-opacity", type=float, default=1.0)
    ap.add_argument("--frame")
    ap.add_argument("--mute", action="store_true")
    ap.add_argument("--layers", help="JSON file with a list of layers (hide areas, shapes, images)")
    ap.add_argument("--print-cmd", action="store_true",
                    help="only print the ffmpeg command (layer PNGs are written next to the output)")
    a = ap.parse_args()

    try:
        layers = load_layers_file(a.layers) if a.layers else []
        opts = ClipOptions(start=a.start, end=a.end, format=a.format, mode=a.mode, crop_pos=a.crop_pos,
                           logo_path=a.logo, logo_pos=a.logo_pos, logo_size=a.logo_size,
                           logo_opacity=a.logo_opacity, frame_path=a.frame, mute=a.mute, layers=layers)
        if a.print_cmd:
            import shlex
            cmd, _ = build_command(a.input, a.output, opts, probe(a.input))
            print(shlex.join(cmd))
        else:
            make_clip(a.input, a.output, opts,
                      on_progress=lambda f: print(f"\r{f * 100:5.1f}%", end="", flush=True))
            print(f"\nSaved {a.output}")
    except ClipError as e:
        raise SystemExit(f"Error: {e}")
