"""
Video clipping engine – command line + the old import path.

The real work now lives in app/render/ (one module per step). This file re-exports it,
so `from app.clipper import make_clip, ClipOptions, ...` keeps working, and it holds the CLI:

    python -m app.clipper input.mp4 out.mp4 --start 5 --end 20 --format portrait --mode blur --logo logo.png
    python -m app.clipper input.mp4 out.mp4 --start 5 --end 20 --layers layers.json --quality draft
    python -m app.clipper stream.mp4 out.mp4 --start 5 --end 20 --layout facecam_top --split 0.45         --facecam-box 0,0.46,0.23,0.24 --game-box 0.25,0,0.75,1 --divider-px 6 --blur-overlap
"""

from __future__ import annotations

import json
from pathlib import Path

from .render import (FORMATS, HIDE_EFFECTS, LAYER_TYPES, LOGO_POSITIONS, MAX_BORDER_PX, MAX_LAYERS,  # noqa: F401
                     MODES, QUALITY, SHAPES, ClipError, ClipOptions, Layer, VideoInfo, blur_radius,
                     build_command, hide_box, layer_pixel_box, layer_window, make_clip, output_size,
                     parse_layers, probe, render_image, render_layer_assets, render_shape, run_ffmpeg)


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


def cli_layout(a):
    """The CLI's split-layout flags -> LayoutOptions (None = the old --mode reframe)."""
    from .render.spec import LayoutSpec, explain, simple_layout
    from pydantic import ValidationError
    try:
        d = simple_layout(a.layout, a.split, a.facecam_box, a.game_box, None, a.divider_color, a.divider_px,
                          a.blur_overlap, a.fit_band)
    except ValueError as e:
        raise ClipError(str(e))
    if d is None:
        return None
    if a.format != "portrait":
        raise ClipError(f"--layout {a.layout} needs --format portrait")
    try:
        return LayoutSpec.model_validate_json(json.dumps(d)).to_options()
    except ValidationError as e:
        raise ClipError(explain(e))


# ---------------------------------------------------------------------------- CLI

if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Trim + reframe + layers + logo/frame a video")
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
    ap.add_argument("--quality", default="medium", choices=list(QUALITY),
                    help="draft = fast + max 720p, medium, high")
    ap.add_argument("--layers", help="JSON file with a list of layers (hide areas, shapes, images)")
    # split layout: facecam + game cut from the same video (portrait only)
    ap.add_argument("--layout", default="full", choices=["full", "facecam_top", "facecam_bottom"])
    ap.add_argument("--split", type=float, help="facecam band height, 0.25-0.60 of the output")
    ap.add_argument("--facecam-box", help="webcam on the source: x,y,w,h as fractions 0-1")
    ap.add_argument("--game-box", help="game on the source: x,y,w,h as fractions 0-1")
    ap.add_argument("--divider-px", type=float, help="line between the bands, 0-12 px (0 = no line)")
    ap.add_argument("--divider-color", help="#RRGGBB (default white)")
    ap.add_argument("--blur-overlap", action="store_true", help="blur the small webcam inside the game band")
    ap.add_argument("--fit-band", action="store_true",
                    help="set the split from the facecam box's shape, so none of the webcam is cut")
    ap.add_argument("--print-cmd", action="store_true",
                    help="only print the ffmpeg command (layer PNGs are written next to the output)")
    a = ap.parse_args()

    try:
        q = QUALITY[a.quality]
        layers = load_layers_file(a.layers) if a.layers else []
        layout = cli_layout(a)
        opts = ClipOptions(start=a.start, end=a.end, format=a.format, mode=a.mode, crop_pos=a.crop_pos,
                           logo_path=a.logo, logo_pos=a.logo_pos, logo_size=a.logo_size,
                           logo_opacity=a.logo_opacity, frame_path=a.frame, mute=a.mute, layers=layers,
                           crf=q["crf"], preset=q["preset"], max_short_side=q["max_short_side"], layout=layout)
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
