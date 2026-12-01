"""
Build the ONE ffmpeg command for a clip:

  source -> hide areas -> reframe OR layout -> shape/image layers -> frame -> logo -> text -> encode
  (optional) cover: a thumbnail shown for the first 0.1 s, before the clip; the sound starts 0.1 s later

Each step lives in its own module and adds filters to one Graph.
"""

from __future__ import annotations

import os
import shutil
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Callable, Optional

from ..config import ROOT, ffmpeg_threads
from ..library import FONTS_DIR
from .core import ClipError, ClipOptions, VideoInfo, clamp, full_output_size, output_size, probe, run_ffmpeg
from .graph import Graph
from .layers import hide_filters, layer_window, render_layer_assets, top_layer_filters
from .overlays import frame_filters, logo_filters
from .layout import LAYOUTS, layout_filters, render_mask, resolve_fit, slot_rects
from .reframe import reframe
from .captions import build_captions_ass
from .text import box_animated, filter_path, text_filters, write_text_files


def build_command(src: str, dst: str, o: ClipOptions, info: VideoInfo,
                  work_dir: Optional[str] = None, cwd: Optional[str] = None) -> tuple[list[str], float]:
    """
    Return (ffmpeg argument list, clip duration). Arguments are a list -> no shell injection.
    Shape/image layers and text files are first written into work_dir (default: next to dst).
    cwd: the folder ffmpeg will run in. Paths inside filters (text .ass files, fonts) are then
    written relative to it, which avoids Windows "C:" escaping problems.
    """
    start = clamp(o.start, 0, info.duration)
    end = clamp(o.end, 0, info.duration)
    if end - start < 0.1:
        raise ClipError("End time must be after start time (min 0.1 s)")
    dur = round(end - start, 3)

    W, H = output_size(o.format, info, o.max_short_side)
    scale = W / full_output_size(o.format, info)[0]   # < 1 for draft quality

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", *ffmpeg_threads(), "-i", src]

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

    wd = work_dir or os.path.dirname(os.path.abspath(dst))
    top_inputs: list[int] = []
    if top_layers:
        stem = Path(dst).stem + "_layer"
        pngs = render_layer_assets([lay for lay, _ in top_layers], W, H, wd, stem, scale)
        for (layer, _), png in zip(top_layers, pngs):
            # animated overlays loop for the whole clip (-ignore_loop 0 = follow the file's endless loop)
            cmd += (["-ignore_loop", "0", "-t", f"{dur:.3f}", "-i", png] if layer.animated else ["-i", png])
            top_inputs.append(next_input)
            next_input += 1

    # a round / rounded facecam bubble needs an alpha mask image
    mask_inputs: dict[str, int] = {}
    if o.layout:
        if o.layout.id not in LAYOUTS:
            raise ClipError(f"Unknown layout '{o.layout.id}'")
        # "Fit band to webcam": the split comes from the facecam region's shape
        o = replace(o, layout=resolve_fit(LAYOUTS[o.layout.id], o.layout, info.width, info.height, W, H))
        for r in slot_rects(LAYOUTS[o.layout.id], W, H, o.layout):
            if r["pip"] in ("circle", "rounded"):
                png = os.path.join(wd, f"{Path(dst).stem}_mask_{r['name']}.png")
                render_mask(r["pip"], r["w"], r["h"]).save(png)
                cmd += ["-loop", "1", "-t", f"{dur:.3f}", "-i", png]
                mask_inputs[r["name"]] = next_input
                next_input += 1

    g = Graph()
    cur = hide_filters(g, hide_layers, info.width, info.height, "0:v")   # 1. on the SOURCE
    if o.layout:                                                         # 2. onto the canvas
        cur = layout_filters(g, cur, o.layout, info.width, info.height, W, H, scale, mask_inputs)
    else:
        cur = reframe(g, cur, o.format, o.mode, o.crop_pos, W, H)
    cur = top_layer_filters(g, top_layers, top_inputs, W, H, cur)        # 3. shapes + images
    if frame_idx is not None:                                            # 4. frame
        cur = frame_filters(g, cur, frame_idx, W, H)
    if logo_idx is not None:                                             # 5. logo
        cur = logo_filters(g, cur, logo_idx, W, H, o.logo_pos, o.logo_size, o.logo_opacity)

    # 6. text blocks, above everything. Each one: its box (PNG input) then its letters (libass).
    texts = []
    for t in o.texts:
        visible, window = layer_window(t, start, dur)
        if visible:
            texts.append((t, window or (0.0, dur)))
    if texts:
        ass_files, boxes = write_text_files(texts, W, H, scale, dur, wd, Path(dst).stem)
        box_inputs = {}
        for i, png in boxes.items():
            # an animated box must be a video stream (looped image) so it can fade
            cmd += (["-loop", "1", "-t", f"{dur:.3f}", "-i", png] if box_animated(texts[i][0]) else ["-i", png])
            box_inputs[i] = next_input
            next_input += 1
        fontsdir = str(ROOT / FONTS_DIR)
        cur = text_filters(g, cur, texts, box_inputs, ass_files, W, H, scale, fontsdir, cwd)
    # 7. captions, on top of everything (one .ass file)
    if o.captions and o.captions.chunks:
        ass = os.path.join(wd, f"{Path(dst).stem}_captions.ass")
        Path(ass).write_text(build_captions_ass(o.captions, W, H, scale, start, dur), encoding="utf-8")
        cur = g.add(cur, f"ass=filename={filter_path(ass, cwd)}:fontsdir={filter_path(str(ROOT / FONTS_DIR), cwd)}",
                    out="v_cap")
    # 8. (optional) the cover: the thumbnail for the first 0.1 s, then the clip (only when asked for,
    #    so every other command stays exactly as it was)
    audio_map = "0:a:0"
    if o.cover_path:
        fps = info.fps if info.fps and info.fps >= 1 else 30.0
        cs = max(0.04, float(o.cover_seconds))
        cmd += ["-loop", "1", "-framerate", f"{fps:g}", "-t", f"{cs:.3f}", "-i", o.cover_path]
        cov = g.add(f"{next_input}:v", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
                                       f"setsar=1,fps={fps:g},format=yuv420p", out="v_cover")
        next_input += 1
        cur = g.add(cur, "setsar=1,format=yuv420p", out="v_main")
        cur = g.add([cov, cur], "concat=n=2:v=1:a=0", out="v_cat")
        if info.has_audio and not o.mute:
            audio_map = g.add("0:a:0", f"adelay={round(cs * 1000)}:all=1", out="aout")
            audio_map = f"[{audio_map}]"
        dur = round(dur + cs, 3)
    g.add(cur, "format=yuv420p", out="vout")

    cmd += ["-filter_complex", g.render(), "-map", "[vout]"]
    if info.has_audio and not o.mute:
        cmd += ["-map", audio_map, "-c:a", "aac", "-b:a", "128k"]
    else:
        cmd += ["-an"]
    cmd += ["-c:v", "libx264", "-preset", o.preset, "-crf", str(int(o.crf)),
            "-movflags", "+faststart", "-t", f"{dur:.3f}", *ffmpeg_threads(),
            "-progress", "pipe:1", "-nostats", dst]
    return cmd, dur


def make_clip(src: str, dst: str, opts: ClipOptions,
              on_progress: Optional[Callable[[float], None]] = None,
              info: Optional[VideoInfo] = None, cwd: Optional[str] = None) -> VideoInfo:
    """Probe (unless info is given) + build + run. Returns the source video's info."""
    info = info or probe(src)
    # Layer PNGs and text files go in a temporary folder that is deleted afterwards.
    # ffmpeg runs in the project root, and the folder is inside it, so filters get short
    # relative paths like  ass=filename=storage/tmp/<id>/clip_text_0.ass
    cwd = cwd or str(ROOT)
    src, dst = os.path.abspath(src), os.path.abspath(dst)
    # paths from the command line may be relative to where the user is, not to the project root
    ab = lambda p: os.path.abspath(p) if p else p   # noqa: E731
    opts = replace(opts, logo_path=ab(opts.logo_path), frame_path=ab(opts.frame_path),
                   layers=[replace(l, image_path=ab(l.image_path)) for l in opts.layers])
    tmp = ROOT / "storage" / "tmp" / uuid.uuid4().hex
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        cmd, dur = build_command(src, dst, opts, info, work_dir=str(tmp), cwd=cwd)
        run_ffmpeg(cmd, dur, on_progress, cwd=cwd)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return info
