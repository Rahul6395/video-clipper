"""
"Facecam + game" split layout from ONE video: swap, overlap blur, the old /api/clip form fields and
the CLI flags. Real ffmpeg renders of a fake stream recording:

  cam.mp4 : 10 s, 1920x1080 testsrc2 + audio, with a solid RED 428x260 box at x=4, y=520 (the "webcam")

Note: testsrc2 itself is red on its left side (x < ~360). The GAME box is put right of the webcam
(like the app's default), where the test picture has almost no red, so "no red in the game band"
means: under 1 % red pixels.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.clipper import build_command, make_clip
from app.render.core import VideoInfo
from app.render.layout import LAYOUTS, LayoutOptions, overlap_px, region_px, slot_rects
from app.render.spec import LayoutSpec, RenderSpec, simple_layout
from conftest import ROOT, ffmpeg, ffprobe_json, video_size_and_duration
from legacy_cases import (CLI_CASES, FORM_CASES, GOLDEN, LAYOUT_CASES, cli_command, command_of, form_defaults,
                          layout_spec_json)

CAM = (4, 520, 428, 260)                                   # the red box, source pixels
CAM_BOX = {"x": 4 / 1920, "y": 520 / 1080, "w": 428 / 1920, "h": 260 / 1080}
GAME_BOX = {"x": 0.25, "y": 0.0, "w": 0.55, "h": 1.0}       # right of the webcam, no red box in it
W, H = 1080, 1920


@pytest.fixture(scope="module")
def cam_video(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("split") / "cam.mp4"
    x, y, w, h = CAM
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30:d=10",
           "-f", "lavfi", "-i", "sine=frequency=440:duration=10",
           "-vf", f"drawbox=x={x}:y={y}:w={w}:h={h}:color=red:t=fill",
           "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-shortest", str(out))
    return out


def frame(path: Path, t: float = 1.0) -> np.ndarray:
    """One decoded frame as an H x W x 3 uint8 array (exact: no PNG / JPG in between)."""
    w, h, _ = video_size_and_duration(path)
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(path), "-frames:v", "1",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(h, w, 3)


def red(a: np.ndarray) -> float:
    """Fraction of clearly red pixels."""
    a = a.astype(int)
    return float(((a[..., 0] > 180) & (a[..., 1] < 70) & (a[..., 2] < 70)).mean())


def white(a: np.ndarray) -> float:
    return float((a.astype(int).min(axis=-1) > 225).mean())


def layout(**kw) -> dict:
    d = {"id": "facecam_game", "slots": {"facecam": {"segments": [{"region": CAM_BOX}]},
                                         "game": {"segments": [{"region": GAME_BOX}]}}}
    d.update(kw)
    return d


def render(src: Path, tmp_path: Path, lay: dict, name="o.mp4", start=1.0, end=3.0, lossless=False) -> Path:
    spec = RenderSpec.model_validate_json(json.dumps(
        {"source_id": "a" * 32, "start": start, "end": end, "output": {"format": "portrait"}, "layout": lay}))
    opts = spec.to_options(str)
    if lossless:   # crf 0 = lossless x264: two renders can be compared pixel for pixel
        opts = replace(opts, crf=0, preset="ultrafast")
    out = tmp_path / name
    make_clip(str(src), str(out), opts)
    return out


# ------------------------------------------------------------------ 1. facecam on top

def test_facecam_top(cam_video, tmp_path):
    out = render(cam_video, tmp_path, layout(), start=1, end=4)
    w, h, dur = video_size_and_duration(out)
    assert (w, h) == (W, H) and abs(dur - 3) < 0.1
    streams = ffprobe_json(out)["streams"]
    assert any(s["codec_type"] == "audio" for s in streams)
    f = frame(out)
    top = round(0.45 * H)                           # 864: the new default split
    assert red(f[:top - 8]) > 0.95                  # the webcam, enlarged
    assert red(f[top + 8:]) < 0.01                  # the game: no webcam in it


# ------------------------------------------------------------------ 2. facecam at the bottom (swap)

def test_facecam_bottom_swaps_the_bands_and_keeps_their_sizes(cam_video, tmp_path):
    f = frame(render(cam_video, tmp_path, layout(swap=True)))
    cut = H - round(0.45 * H)                       # 1056: the facecam band is still 45 % high
    assert red(f[:cut - 8]) < 0.01
    assert red(f[cut + 8:]) > 0.95
    rects = {r["name"]: r for r in slot_rects(LAYOUTS["facecam_game"], W, H, LayoutOptions("facecam_game", swap=True))}
    assert (rects["game"]["y"], rects["game"]["h"]) == (0, 1056)
    assert (rects["facecam"]["y"], rects["facecam"]["h"]) == (1056, 864)


def test_big_facecam_can_be_swapped_too():
    lay = LAYOUTS["big_facecam"]
    normal = {r["name"]: r for r in slot_rects(lay, W, H, LayoutOptions("big_facecam", split=0.6))}
    swapped = {r["name"]: r for r in slot_rects(lay, W, H, LayoutOptions("big_facecam", split=0.6, swap=True))}
    assert normal["facecam"]["y"] > 0 and swapped["facecam"]["y"] == 0                 # bottom -> top
    assert normal["facecam"]["h"] == swapped["facecam"]["h"] == 1152                   # same size


def test_swap_is_only_for_split_layouts():
    with pytest.raises(ValueError, match="can't be swapped"):
        LayoutSpec.model_validate({"id": "full", "swap": True})


# ------------------------------------------------------------------ 3. split + divider

@pytest.mark.parametrize("split", [0.25, 0.60])
def test_split_sizes(cam_video, tmp_path, split):
    f = frame(render(cam_video, tmp_path, layout(split=split, divider={"width": 0})))
    cut = round(split * H)
    assert red(f[:cut - 6]) > 0.95 and red(f[cut + 6:]) < 0.01
    assert red(f[cut - 3:cut]) > 0.9 and red(f[cut:cut + 3]) < 0.05    # the cut is exactly there


@pytest.mark.parametrize("px", [0, 12])
def test_divider_width(cam_video, tmp_path, px):
    f = frame(render(cam_video, tmp_path, layout(divider={"color": "#ffffff", "width": px})))
    cut = round(0.45 * H)
    line = f[cut - 6:cut + 6]                       # a 12 px line is centred on the cut
    if px == 12:
        assert white(line) > 0.95
        assert white(f[cut - 9:cut - 7]) < 0.1     # and is not wider
    else:
        assert white(line) < 0.1


# ------------------------------------------------------------------ 4. overlap blur

BIG_CAM = {"x": 0.0, "y": 0.42, "w": 0.32, "h": 0.36}       # the webcam + some picture around it
OVERLAP_GAME = {"x": 0.0, "y": 0.0, "w": 0.575, "h": 1.0}   # the game box includes the webcam


def overlap_layout(blur: bool) -> dict:
    return layout(blur_overlap=blur, slots={"facecam": {"segments": [{"region": BIG_CAM}]},
                                           "game": {"segments": [{"region": OVERLAP_GAME}]}})


def test_overlap_box_in_source_pixels():
    game = region_px(tuple(OVERLAP_GAME.values()), 1920, 1080)
    cam = region_px(tuple(BIG_CAM.values()), 1920, 1080)
    assert overlap_px(game, cam) == (0, cam[1], cam[2], cam[3])      # the whole webcam box, game-relative
    small = region_px(tuple(CAM_BOX.values()), 1920, 1080)                 # the real webcam box
    assert overlap_px(region_px(tuple(GAME_BOX.values()), 1920, 1080), small) is None   # no overlap


def test_blur_overlap_only_touches_the_game_band(cam_video, tmp_path):
    off = frame(render(cam_video, tmp_path, overlap_layout(False), "off.mp4", lossless=True))
    on = frame(render(cam_video, tmp_path, overlap_layout(True), "on.mp4", lossless=True))
    cut = round(0.45 * H)
    # facecam band: exactly the same pixels with the blur on and off
    assert np.array_equal(on[:cut - 4], off[:cut - 4])
    # game band: changed, but only where the webcam is (mapped from source pixels to the band)
    diff = np.abs(on.astype(int) - off.astype(int)).max(axis=-1) > 8
    assert diff[cut:].mean() > 0.01
    ys, xs = np.nonzero(diff)
    rects = {r["name"]: r for r in slot_rects(LAYOUTS["facecam_game"], W, H, LayoutOptions("facecam_game"))}
    g = rects["game"]
    gx, gy, gw, gh = region_px(tuple(OVERLAP_GAME.values()), 1920, 1080)
    ox, oy, ow, oh = overlap_px((gx, gy, gw, gh), region_px(tuple(BIG_CAM.values()), 1920, 1080))
    sc = max(g["w"] / gw, g["h"] / gh)
    cx, cy = (gw * sc - g["w"]) / 2, (gh * sc - g["h"]) / 2          # the cover crop's offset
    exp = (ox * sc - cx, g["y"] + oy * sc - cy, (ox + ow) * sc - cx, g["y"] + (oy + oh) * sc - cy)
    tol = 8
    assert ys.min() >= exp[1] - tol and ys.max() <= exp[3] + tol
    assert xs.min() >= exp[0] - tol and xs.max() <= exp[2] + tol


def test_blur_overlap_needs_a_facecam_and_a_game():
    with pytest.raises(ValueError, match="blur_overlap needs"):
        LayoutSpec.model_validate({"id": "blur_back", "blur_overlap": True})


# ------------------------------------------------------------------ 5. the browser computes the same

def test_preview_maths_match_the_renderer(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed")
    cases = []
    for lid, split, swap in [("facecam_game", None, False), ("facecam_game", 0.25, True), ("facecam_game", 0.6, True),
                             ("big_facecam", 0.5, True), ("facecam_pip", None, False)]:
        regions = {"facecam": BIG_CAM, "game": OVERLAP_GAME}
        cases.append({"layout": {"id": lid, "split": split, "swap": swap, "regions": regions,
                                 "pip": {"corner": "bottom-right", "size": 0.32, "shape": "circle"}},
                      "W": W, "H": H, "iw": 1920, "ih": 1080})
    f = tmp_path / "cases.json"
    f.write_text(json.dumps(cases))
    r = subprocess.run([node, str(ROOT / "tests/js/layouts_dump.mjs"), str(f)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    for c, js in zip(cases, json.loads(r.stdout)):
        L = c["layout"]
        o = LayoutOptions(L["id"], split=L["split"], swap=L["swap"],
                          regions={k: tuple(v.values()) for k, v in L["regions"].items()})
        py = slot_rects(LAYOUTS[L["id"]], W, H, o)
        assert [{k: p[k] for k in ("name", "x", "y", "w", "h")} for p in py] == js["rects"], L
        cam = region_px(tuple(BIG_CAM.values()), 1920, 1080)
        ov = overlap_px(region_px(tuple(OVERLAP_GAME.values()), 1920, 1080), cam)
        assert js["overlaps"] == {"game": dict(zip("xywh", ov))}


# ------------------------------------------------------------------ 6. old /api/clip form + CLI

def test_requests_without_the_new_fields_build_the_same_commands(tmp_path):
    """The commands were written by the code from BEFORE this feature (tests/legacy_cases.py)."""
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    from app.clipper import parse_layers
    for name, f in FORM_CASES.items():
        f = form_defaults(**f)
        layout_json = simple_layout()                       # no layout fields = "full" = None
        spec = main.form_spec_json("a" * 32, f["start"], f["end"], f["format"], f["mode"], f["crop_pos"], f["logo"],
                                   f["logo_pos"], f["logo_size"], f["logo_opacity"], f["frame"], f["mute"],
                                   parse_layers(f["layers"], {}), layout_json)
        assert command_of(spec, tmp_path) == golden[name], name
    for name, kw in CLI_CASES.items():
        assert cli_command(kw, tmp_path) == golden[name], name
    for name, lay in LAYOUT_CASES.items():                  # layout specs with every value given
        assert command_of(layout_spec_json(lay), tmp_path) == golden[name], name


def test_simple_layout_mapping():
    assert simple_layout() is None
    d = simple_layout("facecam_bottom", 0.3, json.dumps(CAM_BOX), "0.25,0,0.55,1", None, "#FF0000", 8, True)
    assert d["id"] == "facecam_game" and d["swap"] is True and d["split"] == 0.3 and d["blur_overlap"] is True
    assert d["slots"]["game"]["segments"][0]["region"] == GAME_BOX
    assert d["divider"] == {"color": "#FF0000", "width": 8}
    assert simple_layout("facecam_top", divider=False)["divider"] is None
    assert simple_layout("facecam_top")["divider"] == {"color": "#ffffff", "width": 6}     # defaults: layouts.json


@pytest.fixture(scope="module")
def client():
    return TestClient(main.app)


def post_clip(client, video: bytes, **fields):
    data = {"start": "1", "end": "2.5", **{k: str(v) for k, v in fields.items()}}
    return client.post("/api/clip", data=data, files={"video": ("in.mp4", video, "video/mp4")})


@pytest.mark.parametrize("fields,match", [
    ({"layout": "zigzag"}, "layout must be one of: full, facecam_top, facecam_bottom"),
    ({"layout": "facecam_top", "split": 0.7}, "split must be between 0.25 and 0.6"),
    ({"layout": "facecam_top", "facecam_box": "{bad"}, "facecam_box must be JSON"),
    ({"layout": "facecam_top", "facecam_box": '{"x":0,"y":0}'}, "facecam_box needs exactly x, y, w and h"),
    ({"layout": "facecam_top", "game_box": '{"x":0.9,"y":0,"w":0.5,"h":1}'}, "game_box: the region goes outside"),
    ({"layout": "facecam_top", "game_box": "0,0,1,2"}, "game_box: h"),
    ({"layout": "facecam_top", "divider_px": 13}, "divider_px must be between 0 and 12"),
    ({"layout": "facecam_top", "divider_color": "white"}, "divider_color must look like #RRGGBB"),
    ({"layout": "facecam_top", "divider": "maybe"}, "divider must be 'on' or 'off'"),
    ({"layout": "facecam_top", "format": "square"}, "needs format=portrait"),
    ({"split": 0.4}, "split only work with layout=facecam_top or facecam_bottom"),
    ({"blur_overlap": "true"}, "blur_overlap only work with layout"),
])
def test_clip_form_rejects_bad_layout_fields(client, fields, match):
    r = post_clip(client, b"not checked: the fields fail first", **fields)
    assert r.status_code == 400 and match in r.json()["detail"], r.text


def wait_for(client, job_id: str, timeout: float = 120) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("done", "error"):
            return j
        time.sleep(0.2)
    raise AssertionError("job took too long")


def test_clip_form_facecam_bottom_end_to_end(client, cam_video, tmp_path):
    r = post_clip(client, cam_video.read_bytes(), layout="facecam_bottom", facecam_box=json.dumps(CAM_BOX),
                  game_box=json.dumps(GAME_BOX), divider_px=0)
    assert r.status_code == 200, r.text
    j = wait_for(client, r.json()["id"])
    assert j["status"] == "done", j
    out = tmp_path / "form.mp4"
    out.write_bytes(client.get(f"/api/jobs/{r.json()['id']}/download").content)
    w, h, dur = video_size_and_duration(out)
    assert (w, h) == (W, H) and abs(dur - 1.5) < 0.1
    f = frame(out, 0.5)
    cut = H - round(0.45 * H)
    assert red(f[:cut - 8]) < 0.01 and red(f[cut + 8:]) > 0.95


@pytest.mark.parametrize("mode", ["cover", "blur", "fit"])
def test_old_full_modes_still_render_with_logo_and_frame(client, cam_video, tmp_path, assets, mode):
    png = assets["png"].read_bytes()
    from PIL import Image
    fr = tmp_path / "frame.png"
    Image.new("RGBA", (1080, 1920), (0, 0, 0, 0)).save(fr)
    r = client.post("/api/clip", data={"start": "1", "end": "2.5", "format": "portrait", "mode": mode},
                    files={"video": ("in.mp4", cam_video.read_bytes(), "video/mp4"),
                           "logo": ("logo.png", png, "image/png"), "frame": ("frame.png", fr.read_bytes(), "image/png")})
    assert r.status_code == 200, r.text
    j = wait_for(client, r.json()["id"])
    assert j["status"] == "done", j
    out = tmp_path / f"{mode}.mp4"
    out.write_bytes(client.get(f"/api/jobs/{r.json()['id']}/download").content)
    w, h, dur = video_size_and_duration(out)
    assert (w, h) == (W, H) and abs(dur - 1.5) < 0.1


def run_cli(*args) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "app.clipper", *args], capture_output=True, text=True, cwd=ROOT)


def test_cli_layout_flags(cam_video, tmp_path):
    out = tmp_path / "cli.mp4"
    r = run_cli(str(cam_video), str(out), "--start", "1", "--end", "2", "--layout", "facecam_bottom",
                "--split", "0.4", "--facecam-box", ",".join(str(v) for v in CAM_BOX.values()),
                "--game-box", "0.25,0,0.55,1", "--divider-px", "0")
    assert r.returncode == 0, r.stderr
    f = frame(out, 0.5)
    cut = H - round(0.4 * H)
    assert red(f[:cut - 8]) < 0.01 and red(f[cut + 8:]) > 0.95


@pytest.mark.parametrize("args,match", [
    (["--layout", "facecam_top", "--split", "0.9"], "split must be between"),
    (["--layout", "facecam_top", "--format", "square"], "needs --format portrait"),
    (["--game-box", "0,0,1,1"], "only work with layout"),
    (["--layout", "facecam_top", "--divider-px", "20"], "divider_px must be between 0 and 12"),
])
def test_cli_rejects_bad_layout_flags(cam_video, tmp_path, args, match):
    r = run_cli(str(cam_video), str(tmp_path / "x.mp4"), "--start", "1", "--end", "2", *args)
    assert r.returncode != 0 and match in r.stderr, r.stderr


def test_cli_print_cmd_without_layout_is_unchanged(cam_video, tmp_path):
    """--print-cmd for an old CLI call equals build_command() with the same ClipOptions."""
    import shlex
    from app.clipper import QUALITY, ClipOptions, probe
    q = QUALITY["medium"]
    r = run_cli(str(cam_video), str(tmp_path / "x.mp4"), "--start", "1", "--end", "2", "--mode", "blur", "--print-cmd")
    assert r.returncode == 0, r.stderr
    cmd, _ = build_command(str(cam_video), str(tmp_path / "x.mp4"),
                           ClipOptions(start=1, end=2, mode="blur", crf=q["crf"], preset=q["preset"], max_short_side=q["max_short_side"]), probe(str(cam_video)))
    assert r.stdout.strip() == shlex.join(cmd)
