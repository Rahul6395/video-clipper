"""Phase 3: layouts (slots, split, background, divider, facecam bubble) and facecam detection."""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

import app.main as main
from app.config import ROOT
from app.render import make_clip
from app.render.layout import DATA, LAYOUTS, LayoutOptions, default_region, dividers, slot_rects
from app.render.spec import RenderSpec, explain
from conftest import ffmpeg, grab_frame, video_size_and_duration

SID = "a" * 32
SIZES = {"portrait": (1080, 1920), "square": (1080, 1080), "landscape": (1920, 1080)}


def spec(**kw) -> RenderSpec:
    return RenderSpec.model_validate_json(json.dumps({"source_id": SID, "start": 0, "end": 2, **kw}))


def bad(**kw) -> str:
    with pytest.raises(ValidationError) as e:
        spec(**kw)
    return explain(e.value)


@pytest.fixture(scope="module")
def boxes_video(tmp_path_factory):
    """Black 1920x1080 video with a RED box (100,100,400,300) and a GREEN box (1400,600,400,300)."""
    p = tmp_path_factory.mktemp("lay") / "boxes.mp4"
    ffmpeg("-f", "lavfi", "-i", "color=black:s=1920x1080:r=30:d=3",
           "-vf", "drawbox=x=100:y=100:w=400:h=300:color=red:t=fill,drawbox=x=1400:y=600:w=400:h=300:color=lime:t=fill",
           "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12", "-pix_fmt", "yuv420p", str(p))
    return p


def mean(img, box):
    x, y, w, h = box
    px = list(img.crop((x, y, x + w, y + h)).get_flattened_data())
    return tuple(sum(p[i] for p in px) / len(px) for i in range(3))


# ------------------------------------------------------------------ the layouts file

def test_layouts_file():
    ids = [l["id"] for l in DATA["layouts"]]
    assert len(ids) == len(set(ids))
    assert set(ids) == {"full", "facecam_game", "big_facecam", "blur_back", "original", "three_bands",
                        "square_game", "facecam_pip"}
    for lay in DATA["layouts"]:
        assert lay["slots"] and set(lay["formats"]) <= {"portrait", "square", "landscape", "original"}
        for s in lay["slots"]:
            assert s["kind"] in DATA["kinds"]
    for fmt in ("square", "landscape"):   # spec: square + landscape get full, original, blur_back, facecam_pip
        assert {l["id"] for l in DATA["layouts"] if fmt in l["formats"]} == {"full", "original", "blur_back", "facecam_pip"}


def test_layouts_endpoint():
    assert TestClient(main.app).get("/api/layouts").json()["layouts"][0]["id"] == "full"


@pytest.mark.parametrize("lid,split", [("facecam_game", None), ("facecam_game", 0.25), ("facecam_game", 0.6),
                                       ("big_facecam", None), ("three_bands", None)])
def test_bands_tile_the_canvas_without_gaps(lid, split):
    rects = slot_rects(LAYOUTS[lid], 1080, 1920, LayoutOptions(id=lid, split=split))
    rects.sort(key=lambda r: r["y"])
    assert rects[0]["y"] == 0 and rects[-1]["y"] + rects[-1]["h"] == 1920
    for a, b in zip(rects, rects[1:]):
        assert a["y"] + a["h"] == b["y"]            # no gap, no overlap
    assert all(r["w"] == 1080 and r["h"] % 2 == 0 for r in rects)


def test_split_is_clamped_and_defaults():
    lay = LAYOUTS["facecam_game"]
    assert slot_rects(lay, 1080, 1920, LayoutOptions(id="facecam_game"))[0]["h"] == 864          # 0.45 default (layouts.json)
    assert slot_rects(lay, 1080, 1920, LayoutOptions(id="facecam_game", split=0.9))[0]["h"] == 1152   # max 0.6


def test_default_region_is_a_centred_cover_crop():
    r = {"w": 1080, "h": 1920, "fit": False}
    x, y, w, h = default_region(r, 1920, 1080)      # 9:16 slot from a 16:9 video
    assert abs(w * 1920 / (h * 1080) - 1080 / 1920) < 1e-6 and abs(x - (1 - w) / 2) < 1e-9 and h == 1


def test_pip_bubble_in_the_corner():
    lay = LAYOUTS["facecam_pip"]
    o = LayoutOptions(id="facecam_pip", pip_corner="top-left", pip_size=0.3, pip_shape="rounded")
    pip = next(r for r in slot_rects(lay, 1080, 1920, o) if r["pip"])
    assert (pip["x"], pip["y"]) == (42, 42) and pip["w"] == 324 and pip["pip"] == "rounded"


def test_dividers_are_between_bands():
    rects = slot_rects(LAYOUTS["three_bands"], 1080, 1920, LayoutOptions(id="three_bands"))
    assert dividers(rects, 1920) == [640, 1280]


# ------------------------------------------------------------------ validation

@pytest.mark.parametrize("kw,match", [
    ({"layout": {"id": "zigzag"}}, "unknown layout 'zigzag'"),
    ({"output": {"format": "landscape"}, "layout": {"id": "facecam_game"}}, "not available for landscape"),
    ({"layout": {"id": "full", "slots": {"facecam": {"segments": [{}]}}}}, "has no slot ['facecam']"),
    ({"layout": {"id": "facecam_game", "split": 0.9}}, "split must be between 0.25 and 0.6"),
    ({"layout": {"id": "full", "split": 0.5}}, "has no split"),
    ({"layout": {"id": "full", "background": "blur"}}, "has no background choice"),
    ({"layout": {"id": "full", "pip": {}}}, "has no facecam bubble"),
    ({"layout": {"id": "full", "slots": {"game": {"segments": [{"region": {"x": 0.9, "y": 0, "w": 0.2, "h": 1}}]}}}},
     "region goes outside"),
    ({"layout": {"id": "full", "slots": {"game": {"segments": [{}, {}]}}}}, "at most 1 item"),
    ({"layout": {"id": "full", "slots": {"game": {"segments": [{"source_id": "b" * 32}]}}}}, "Phase 3b"),
    ({"layout": {"id": "facecam_game", "divider": {"width": 13}}}, "layout.divider.width"),
    ({"layout": {"id": "facecam_pip", "pip": {"shape": "star"}}}, "layout.pip.shape"),
])
def test_bad_layouts(kw, match):
    assert match in bad(**kw)


def test_old_spec_without_layout_still_uses_the_old_reframe():
    o = spec(reframe={"mode": "blur"}).to_options(str)
    assert o.layout is None and o.mode == "blur"


# ------------------------------------------------------------------ real renders

def render(src, tmp_path, name="o.mp4", **kw):
    out = tmp_path / name
    make_clip(str(src), str(out), spec(**kw).to_options(str))
    return out


ALL = [(l["id"], f) for l in DATA["layouts"] for f in l["formats"] if f != "original"]


@pytest.mark.parametrize("lid,fmt", ALL)
def test_every_layout_renders_at_the_right_size(assets, tmp_path, lid, fmt):
    out = render(assets["landscape"], tmp_path, start=1, end=2.5, output={"format": fmt, "quality": "draft"},
                 layout={"id": lid})
    w, h, dur = video_size_and_duration(out)
    W, H = SIZES[fmt]
    k = 720 / min(W, H)
    assert (w, h) == (round(W * k / 2) * 2, round(H * k / 2) * 2) and abs(dur - 1.5) < 0.15


def test_original_format_layouts(assets, tmp_path):
    for lid in ("full", "facecam_pip"):
        out = render(assets["portrait"], tmp_path, f"{lid}.mp4", start=1, end=2, output={"format": "original"},
                     layout={"id": lid})
        assert video_size_and_duration(out)[:2] == (720, 1280)


def test_regions_fill_the_right_slots(boxes_video, tmp_path):
    """facecam slot = the red box, game slot = the green box -> top band red, bottom band green."""
    red = {"x": 100 / 1920, "y": 100 / 1080, "w": 400 / 1920, "h": 284 / 1080}     # ~ the slot's shape
    green = {"x": 1400 / 1920, "y": 600 / 1080, "w": 280 / 1920, "h": 298 / 1080}
    out = render(boxes_video, tmp_path, layout={"id": "facecam_game", "split": 0.4, "slots": {
        "facecam": {"segments": [{"region": red}]}, "game": {"segments": [{"region": green}]}},
        "divider": {"color": "#ffffff", "width": 8}})
    f = grab_frame(out, 1, tmp_path / "f.png")
    r, g, b = mean(f, (40, 40, 1000, 680))
    assert r > 200 and g < 60 and b < 60
    r, g, b = mean(f, (40, 820, 1000, 1060))
    assert g > 200 and r < 60 and b < 60
    assert min(f.getpixel((540, 768))) > 220          # the white divider line between the bands


def test_pip_circle_shows_the_game_in_its_corners(boxes_video, tmp_path):
    out = render(boxes_video, tmp_path, output={"format": "square"}, layout={
        "id": "facecam_pip", "pip": {"corner": "top-left", "size": 0.4, "shape": "circle"},
        "slots": {"facecam": {"segments": [{"region": {"x": 100 / 1920, "y": 100 / 1080, "w": 300 / 1920, "h": 300 / 1080}}]},
                  "game": {"segments": [{"region": {"x": 1400 / 1920, "y": 600 / 1080, "w": 300 / 1920, "h": 300 / 1080}}]}}})
    f = grab_frame(out, 1, tmp_path / "f.png")
    m, d = 42, 432                                    # bubble at 4 % margin, 40 % of 1080 wide
    c = f.getpixel((m + d // 2, m + d // 2))          # centre: facecam (red)
    corner = f.getpixel((m + 8, m + 8))               # corner of the bubble's box: outside the circle -> game (green)
    assert c[0] > 200 and c[1] < 60
    assert corner[1] > 200 and corner[0] < 60


def test_square_game_with_black_background(boxes_video, tmp_path):
    out = render(boxes_video, tmp_path, layout={"id": "square_game", "background": "black"})
    f = grab_frame(out, 1, tmp_path / "f.png")
    assert max(mean(f, (0, 0, 1080, 400))) < 20       # black above the square


def test_layers_hide_areas_and_text_still_work_with_a_layout(boxes_video, tmp_path):
    out = render(boxes_video, tmp_path, layout={"id": "facecam_game"},
                 layers=[{"type": "hide", "effect": "solid", "fill": "#0000ff", "x": 0, "y": 0, "w": 1, "h": 1}],
                 texts=[{"type": "text", "lines": ["HI"], "font": "anton", "size": 80,
                         "x": 0.4, "y": 0.45, "w": 0.2, "h": 0.1}])
    f = grab_frame(out, 1, tmp_path / "f.png")
    assert mean(f, (40, 40, 1000, 600))[2] > 200      # the hide area (blue) is in the facecam band too


# ------------------------------------------------------------------ facecam detection

@pytest.fixture(scope="module")
def cam_video(tmp_path_factory):
    """testsrc2 game + the astronaut photo as a webcam (400x400, white border) bottom-right."""
    p = tmp_path_factory.mktemp("cam") / "cam.mp4"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30:d=6", "-loop", "1",
           "-i", str(ROOT / "tests/fixtures/astronaut.png"), "-filter_complex",
           "[1:v]scale=400:400,drawbox=x=0:y=0:w=iw:h=ih:color=white:t=6[cam];[0:v][cam]overlay=1480:640:shortest=1",
           "-c:v", "libx264", "-preset", "ultrafast", "-t", "6", str(p))
    return p


def iou(a, b):
    ix = max(0, min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"]))
    iy = max(0, min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"]))
    i = ix * iy
    return i / (a["w"] * a["h"] + b["w"] * b["h"] - i)


def test_detects_the_webcam(cam_video):
    from app.detect.facecam import detect_facecam
    r = detect_facecam(str(cam_video), 0, 6)
    true = {"x": 1480 / 1920, "y": 640 / 1080, "w": 400 / 1920, "h": 400 / 1080}
    assert r["found"] and r["confidence"] >= 0.5
    print("IoU", iou(r["box"], true))
    assert iou(r["box"], true) > 0.5


def test_moving_face_is_not_a_facecam(tmp_path):
    """A face that moves across the screen is part of the game, not a webcam."""
    from app.detect.facecam import detect_facecam
    p = tmp_path / "moving.mp4"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30:d=6", "-loop", "1",
           "-i", str(ROOT / "tests/fixtures/astronaut.png"), "-filter_complex",
           "[1:v]scale=400:400[cam];[0:v][cam]overlay=x='t*250':y=300:shortest=1",
           "-c:v", "libx264", "-preset", "ultrafast", "-t", "6", str(p))
    assert detect_facecam(str(p), 0, 6)["found"] is False


def test_no_face_at_all(assets):
    from app.detect.facecam import detect_facecam
    assert detect_facecam(str(assets["landscape"]), 0, 10) == {"found": False, "box": None, "confidence": 0.0}


def test_detect_endpoint(cam_video):
    c = TestClient(main.app)
    data = cam_video.read_bytes()
    meta = c.post("/api/sources", content=json.dumps({"filename": "cam.mp4", "size": len(data)})).json()
    cs = meta["chunk_size"]
    for i in range(meta["total_chunks"]):
        c.put(f"/api/sources/{meta['id']}/chunk?index={i}", content=data[i * cs:(i + 1) * cs])
    assert c.post(f"/api/sources/{meta['id']}/complete").status_code == 200
    r = c.post(f"/api/sources/{meta['id']}/detect-facecam", content=b"{}")
    assert r.status_code == 200, r.text
    for _ in range(100):
        j = c.get(f"/api/jobs/{r.json()['id']}").json()
        if j["status"] in ("done", "error"):
            break
        time.sleep(0.2)
    assert j["status"] == "done" and j["result"]["found"] is True
    assert c.post(f"/api/sources/{meta['id']}/detect-facecam", content=b'{"start": -1}').status_code == 400
