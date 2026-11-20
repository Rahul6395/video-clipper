"""
Build the ONE ffmpeg command for a clip:

  source -> hide areas -> reframe -> shape/image layers -> frame -> logo -> encode

Each step lives in its own module and adds filters to one Graph.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Callable, Optional

from .core import ClipError, ClipOptions, VideoInfo, clamp, full_output_size, output_size, probe, run_ffmpeg
from .graph import Graph
from .layers import hide_filters, layer_window, render_layer_assets, top_layer_filters
from .overlays import frame_filters, logo_filters
from .reframe import reframe


def build_command(src: str, dst: str, o: ClipOptions, info: VideoInfo,
                  work_dir: Optional[str] = None) -> tuple[list[str], float]:
    """
    Return (ffmpeg argument list, clip duration). Arguments are a list -> no shell injection.
    Shape/image layers are first drawn as PNG files into work_dir (default: next to dst).
    """
    start = clamp(o.start, 0, info.duration)
    end = clamp(o.end, 0, info.duration)
    if end - start < 0.1:
        raise ClipError("End time must be after start time (min 0.1 s)")
    dur = round(end - start, 3)

    W, H = output_size(o.format, info, o.max_short_side)
    scale = W / full_output_size(o.format, info)[0]   # < 1 for draft quality

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", src]

    # inputs: 0 = video, then frame, logo, then one PNG per shape/image layer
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

    top_inputs: list[int] = []
    if top_layers:
        stem = Path(dst).stem + "_layer"
        pngs = render_layer_assets([lay for lay, _ in top_layers], W, H,
                                   work_dir or os.path.dirname(os.path.abspath(dst)), stem, scale)
        for png in pngs:
            cmd += ["-i", png]
            top_inputs.append(next_input)
            next_input += 1

    g = Graph()
    cur = hide_filters(g, hide_layers, info.width, info.height, "0:v")   # 1. on the SOURCE
    cur = reframe(g, cur, o.format, o.mode, o.crop_pos, W, H)            # 2. onto the canvas
    cur = top_layer_filters(g, top_layers, top_inputs, W, H, cur)        # 3. shapes + images
    if frame_idx is not None:                                            # 4. frame
        cur = frame_filters(g, cur, frame_idx, W, H)
    if logo_idx is not None:                                             # 5. logo, on top
        cur = logo_filters(g, cur, logo_idx, W, H, o.logo_pos, o.logo_size, o.logo_opacity)
    g.add(cur, "format=yuv420p", out="vout")

    cmd += ["-filter_complex", g.render(), "-map", "[vout]"]
    if info.has_audio and not o.mute:
        cmd += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "128k"]
    else:
        cmd += ["-an"]
    cmd += ["-c:v", "libx264", "-preset", o.preset, "-crf", str(int(o.crf)),
            "-movflags", "+faststart", "-t", f"{dur:.3f}",
            "-progress", "pipe:1", "-nostats", dst]
    return cmd, dur


def make_clip(src: str, dst: str, opts: ClipOptions,
              on_progress: Optional[Callable[[float], None]] = None,
              info: Optional[VideoInfo] = None, cwd: Optional[str] = None) -> VideoInfo:
    """Probe (unless info is given) + build + run. Returns the source video's info."""
    info = info or probe(src)
    # layer PNGs go in a temporary folder that is deleted afterwards
    with tempfile.TemporaryDirectory(prefix="clip_layers_") as tmp:
        cmd, dur = build_command(src, dst, opts, info, work_dir=tmp)
        run_ffmpeg(cmd, dur, on_progress, cwd=cwd)
    return info
