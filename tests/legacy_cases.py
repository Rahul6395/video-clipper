"""
Old-style requests (the /api/clip form and the CLI, WITHOUT the split-layout fields) and the ffmpeg
commands they built before the swap / overlap-blur / layout form fields were added.

tests/fixtures/legacy_commands.json holds those commands. It was written by the code from BEFORE the
change, and test_split_layout.py checks that today's code still builds exactly the same commands.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.clipper import ClipOptions, VideoInfo, build_command, parse_layers

GOLDEN = Path(__file__).with_name("fixtures") / "legacy_commands.json"
INFO = VideoInfo(width=1920, height=1080, duration=10.0, has_audio=True)
HIDE = json.dumps([{"type": "hide", "effect": "blur", "x": 0.8, "y": 0.05, "w": 0.15, "h": 0.1}])

# form fields of POST /api/clip (logo / frame are asset ids here, the files are not needed)
FORM_CASES = {
    "portrait_cover_logo_frame": dict(start=1, end=5, format="portrait", mode="cover", crop_pos=0.3,
                                      logo="b" * 32, logo_pos="bottom-left", logo_size=0.2, logo_opacity=0.8,
                                      frame="c" * 32),
    "portrait_blur_muted": dict(start=0, end=4, format="portrait", mode="blur", mute=True),
    "portrait_fit": dict(start=2, end=6, format="portrait", mode="fit"),
    "square_cover_hide": dict(start=0.5, end=3, format="square", mode="cover", layers=HIDE),
    "landscape_blur_logo": dict(start=0, end=2, format="landscape", mode="blur", logo="b" * 32),
    "original_cover": dict(start=0, end=2, format="original", mode="cover"),
}

# CLI options (ClipOptions made directly, like `python -m app.clipper`)
CLI_CASES = {
    "cli_portrait_cover": dict(start=1, end=5, format="portrait", mode="cover", crop_pos=0.7),
    "cli_portrait_blur_logo_frame": dict(start=1, end=5, format="portrait", mode="blur",
                                         logo_path="logo.png", frame_path="frame.png"),
    "cli_square_fit_muted": dict(start=0, end=3, format="square", mode="fit", mute=True),
}

# /api/render specs WITH a layout but every value given (so new defaults don't apply)
REGION = lambda x, y, w, h: {"segments": [{"region": {"x": x, "y": y, "w": w, "h": h}}]}  # noqa: E731
LAYOUT_CASES = {
    "layout_facecam_game": {"id": "facecam_game", "split": 0.4,
                            "slots": {"facecam": REGION(0, 0.46, 0.23, 0.24), "game": REGION(0.25, 0, 0.5, 1)},
                            "divider": {"color": "#ffffff", "width": 4}},
    "layout_big_facecam": {"id": "big_facecam", "split": 0.6, "divider": {"color": "#ff0000", "width": 12}},
    "layout_pip": {"id": "facecam_pip", "pip": {"corner": "top-left", "size": 0.3, "shape": "rect"}},
}


def form_defaults(**kw) -> dict:
    d = dict(format="portrait", mode="cover", crop_pos=0.5, logo=None, logo_pos="top-right", logo_size=0.18,
             logo_opacity=1.0, frame=None, mute=False, layers=None)
    d.update(kw)
    return d


def command_of(spec_json: dict, tmp: Path) -> list[str]:
    from app.render.spec import RenderSpec
    spec = RenderSpec.model_validate_json(json.dumps(spec_json))
    opts = spec.to_options(lambda aid: f"{aid}.png")
    return build_command("in.mp4", "out.mp4", opts, INFO, work_dir=str(tmp))[0]


def cli_command(kw: dict, tmp: Path) -> list[str]:
    return build_command("in.mp4", "out.mp4", ClipOptions(**kw), INFO, work_dir=str(tmp))[0]


def layout_spec_json(layout: dict) -> dict:
    return {"source_id": "a" * 32, "start": 1, "end": 5, "output": {"format": "portrait"}, "layout": layout}


def old_form_spec_json(f: dict) -> dict:
    """How /api/clip turned the form into a RenderSpec BEFORE the change (kept here to write the file)."""
    layer_list = parse_layers(f["layers"], {})
    from app.main import layer_to_spec
    return {
        "source_id": "a" * 32, "start": max(0.0, f["start"]), "end": f["end"],
        "output": {"format": f["format"], "quality": "medium"},
        "reframe": {"mode": f["mode"], "crop_pos": max(0, min(1, f["crop_pos"]))},
        "frame": {"asset_id": f["frame"]} if f["frame"] else None,
        "logo": {"asset_id": f["logo"], "pos": f["logo_pos"], "size": max(0.02, min(1, f["logo_size"])),
                 "opacity": max(0, min(1, f["logo_opacity"]))} if f["logo"] else None,
        "mute": f["mute"], "layers": [layer_to_spec(l) for l in layer_list],
    }


if __name__ == "__main__":   # write the golden file (run ONCE, with the old code)
    import sys
    import tempfile
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    if GOLDEN.exists() and "--force" not in sys.argv:
        raise SystemExit(f"{GOLDEN} exists: it must stay the OLD output. Use --force only on purpose.")
    tmp = Path(tempfile.mkdtemp())
    out = {}
    for name, f in FORM_CASES.items():
        out[name] = command_of(old_form_spec_json(form_defaults(**f)), tmp)
    for name, kw in CLI_CASES.items():
        out[name] = cli_command(kw, tmp)
    for name, lay in LAYOUT_CASES.items():
        out[name] = command_of(layout_spec_json(lay), tmp)
    text = json.dumps(out, indent=1).replace(str(tmp), "<WORK>").replace(json.dumps(str(tmp))[1:-1], "<WORK>")
    GOLDEN.write_text(text, encoding="utf-8")
    print(f"wrote {len(out)} commands to {GOLDEN}")
