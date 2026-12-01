"""
FACECAM box of any shape + "Fit band to webcam" (fit_facecam), and the smart start's detection.

  fit on  : split = facecam band width / (box ratio x output height), clamped to the layout's range
            -> a 428x260 webcam in 1080x1920 needs split 1080 / (428/260 * 1920) = 0.342
  fit off : the box is cover-cropped into its band (fills it, centre crop = a bigger face)
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from app.clipper import build_command, make_clip
from app.detect.facecam import detect_facecam
from app.render.core import VideoInfo
from app.render.layout import LAYOUTS, LayoutOptions, fit_split, resolve_fit, slot_rects
from app.render.spec import LayoutSpec, RenderSpec, simple_layout
from conftest import ROOT, video_size_and_duration
from webcam_fixture import CAM_BOX, astro_cam_video, iou, red_cam_video

INFO = VideoInfo(width=1920, height=1080, duration=10.0, has_audio=True)
W, H = 1080, 1920
CAM_T = tuple(CAM_BOX.values())
GAME_BOX = {"x": 0.25, "y": 0.0, "w": 0.55, "h": 1.0}     # right of the webcam


def graph_of(layout: dict) -> str:
    spec = RenderSpec.model_validate_json(json.dumps(
        {"source_id": "a" * 32, "start": 1, "end": 3, "output": {"format": "portrait"}, "layout": layout}))
    cmd, _ = build_command("in.mp4", "out.mp4", spec.to_options(str), INFO)
    return cmd[cmd.index("-filter_complex") + 1]


def cam_layout(**kw) -> dict:
    d = {"id": "facecam_game", "slots": {"facecam": {"segments": [{"region": CAM_BOX}]},
                                         "game": {"segments": [{"region": GAME_BOX}]}}}
    d.update(kw)
    return d


# ------------------------------------------------------------------ unit: the split

def test_fit_split_for_a_428x260_webcam():
    S = fit_split(LAYOUTS["facecam_game"], CAM_T, 1920, 1080, W, H)
    assert S == pytest.approx(1080 / (428 / 260 * 1920))
    assert round(S, 2) == 0.34
    rects = slot_rects(LAYOUTS["facecam_game"], W, H, LayoutOptions("facecam_game", split=S))
    cam = next(r for r in rects if r["name"] == "facecam")
    assert cam["h"] == 656 and abs(cam["w"] / cam["h"] - 428 / 260) < 0.01    # same shape: nothing is cut


def test_fit_split_is_clamped():
    lay = LAYOUTS["facecam_game"]
    assert fit_split(lay, (0, 0, 0.5, 0.05), 1920, 1080, W, H) == 0.25     # very wide box -> min
    assert fit_split(lay, (0, 0, 0.05, 0.5), 1920, 1080, W, H) == 0.6      # very tall box -> max
    big = LAYOUTS["big_facecam"]
    assert fit_split(big, (0, 0, 0.05, 0.5), 1920, 1080, W, H) == 0.75     # its own range
    assert fit_split(LAYOUTS["facecam_pip"], CAM_T, 1920, 1080, W, H) is None   # a bubble has no split


def test_fit_on_cover_crops_nothing():
    g = graph_of(cam_layout(fit_facecam=True))
    # the whole 428x260 webcam is scaled into a 1080x656 band: the last crop removes (almost) nothing
    assert "crop=428:260:4:520,scale=1080:656:force_original_aspect_ratio=increase,crop=1080:656" in g


def test_fit_off_split_045_cover_crops_the_sides():
    g = graph_of(cam_layout(split=0.45))
    # 428x260 into 1080x864: scaled to 1422x864, then 1080 of its width kept (the middle) = a bigger face
    assert "crop=428:260:4:520,scale=1080:864:force_original_aspect_ratio=increase,crop=1080:864" in g
    o = LayoutOptions("facecam_game", split=0.45, regions={"facecam": CAM_T})
    cam = next(r for r in slot_rects(LAYOUTS["facecam_game"], W, H, o) if r["name"] == "facecam")
    scale = max(cam["w"] / 428, cam["h"] / 260)
    assert scale == pytest.approx(864 / 260) and round(428 * scale) - cam["w"] > 300   # ~342 px cut, both sides


def test_fit_ignores_the_given_split_and_swap_keeps_it():
    o = LayoutOptions("facecam_game", split=0.55, swap=True, fit_facecam=True, regions={"facecam": CAM_T})
    r = resolve_fit(LAYOUTS["facecam_game"], o, 1920, 1080, W, H)
    assert r.split == pytest.approx(0.3417, abs=1e-3) and r.swap
    rects = {x["name"]: x for x in slot_rects(LAYOUTS["facecam_game"], W, H, r)}
    assert rects["facecam"]["y"] == H - 656 and rects["facecam"]["h"] == 656


def test_old_specs_without_fit_are_unchanged():
    """A ratio-locked box (an old project) and no fit_facecam: the given split is used, as before."""
    locked = {"x": 0.0, "y": 0.46, "w": 0.2453, "h": 0.2415}   # ~1080:768 shape, like the old lock made it
    g = graph_of(cam_layout(split=0.4, slots={"facecam": {"segments": [{"region": locked}]}}))
    assert "scale=1080:768:force_original_aspect_ratio=increase,crop=1080:768" in g


@pytest.mark.parametrize("lay,match", [
    ({"id": "full", "fit_facecam": True}, "fit_facecam needs a layout with a facecam band"),
    ({"id": "facecam_pip", "fit_facecam": True}, "fit_facecam needs a layout with a facecam band"),
    ({"id": "three_bands", "fit_facecam": True}, "fit_facecam needs a layout with a facecam band"),
])
def test_fit_only_on_layouts_with_a_facecam_band(lay, match):
    with pytest.raises(ValueError, match=match):
        LayoutSpec.model_validate(lay)


def test_fit_band_in_the_form_and_cli_options():
    d = simple_layout("facecam_top", facecam_box=json.dumps(CAM_BOX), fit_band=True)
    assert d["fit_facecam"] is True
    with pytest.raises(ValueError, match="fit_band needs facecam_box"):
        simple_layout("facecam_top", fit_band=True)
    with pytest.raises(ValueError, match="fit_band only work with layout"):
        simple_layout("full", fit_band=True)


def test_fit_matches_the_browser():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed")
    boxes = [CAM_T, (0.1, 0.2, 0.3, 0.1), (0.0, 0.0, 0.05, 0.6), (0.3, 0.3, 0.123, 0.0777)]
    js = f"""
      import {{ readFileSync }} from 'node:fs';
      globalThis.fetch = async () => ({{ json: async () => JSON.parse(readFileSync('app/render/layouts.json', 'utf8')) }});
      const L = await import('./static/js/layouts.js'); await L.loadLayouts();
      const boxes = {json.dumps(boxes)};
      const out = [];
      for (const id of ['facecam_game', 'big_facecam']) for (const [x, y, w, h] of boxes)
        out.push(L.fitSplit(L.LAYOUTS[id], {{ x, y, w, h }}, 1920, 1080, {W}, {H}));
      process.stdout.write(JSON.stringify(out));
    """
    r = subprocess.run([node, "--input-type=module", "-e", js], capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, r.stderr
    py = [fit_split(LAYOUTS[i], b, 1920, 1080, W, H) for i in ("facecam_game", "big_facecam") for b in boxes]
    assert json.loads(r.stdout) == pytest.approx(py, abs=1e-12)


# ------------------------------------------------------------------ renders

def frame(path: Path, t: float = 1.0) -> np.ndarray:
    w, h, _ = video_size_and_duration(path)
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(path), "-frames:v", "1",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(h, w, 3)


def red(a: np.ndarray) -> float:
    a = a.astype(int)
    return float(((a[..., 0] > 180) & (a[..., 1] < 70) & (a[..., 2] < 70)).mean())


def render(src: Path, out: Path, layout: dict) -> Path:
    spec = RenderSpec.model_validate_json(json.dumps(
        {"source_id": "a" * 32, "start": 1, "end": 3, "output": {"format": "portrait"}, "layout": layout}))
    make_clip(str(src), str(out), spec.to_options(str))
    return out


def test_red_webcam_with_fit_fills_the_top_band(tmp_path):
    """The red box passed in as if detected + Fit: top band = the whole webcam, nothing of it below."""
    src = red_cam_video(tmp_path / "red.mp4")
    out = render(src, tmp_path / "o.mp4", cam_layout(fit_facecam=True))
    w, h, _ = video_size_and_duration(out)
    f = frame(out)
    cut = 656
    assert (w, h) == (W, H)
    assert red(f[:cut - 6]) > 0.95
    assert red(f[cut + 6:]) < 0.01


def test_detected_webcam_with_fit(tmp_path):
    """Smart start on the server side: detect the astronaut webcam, then render it with Fit."""
    src = astro_cam_video(tmp_path / "astro.mp4")
    r = detect_facecam(str(src), 0, 6)
    assert r["found"] and iou(r["box"], CAM_BOX) > 0.5, r
    out = render(src, tmp_path / "o.mp4", cam_layout(fit_facecam=True, slots={
        "facecam": {"segments": [{"region": r["box"]}]}, "game": {"segments": [{"region": GAME_BOX}]}}))
    S = fit_split(LAYOUTS["facecam_game"], tuple(r["box"].values()), 1920, 1080, W, H)
    cut = round(S * H)
    f = frame(out)
    assert 0.3 < red(f[:cut - 6]) < 0.7          # the webcam (red inside + the photo) fills the band
    assert red(f[cut + 6:]) < 0.01                # the game: no webcam in it
