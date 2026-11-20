"""Phase 4: overlay packs – manifest, validation, tiers, real renders (incl. animated)."""

from __future__ import annotations

import json
import re

import pytest
from PIL import Image
from pydantic import ValidationError

from app import config
from app.config import ROOT
from app.library import OVERLAYS
from app.render import make_clip
from app.render.spec import RenderSpec, explain
from conftest import ffmpeg, grab_frame, video_size_and_duration

MANIFEST = json.loads((ROOT / "static/overlays/packs.json").read_text(encoding="utf-8"))
SID = "a" * 32


def overlay(oid, **kw):
    it = OVERLAYS[oid]
    w = kw.pop("w", it["w"])
    h = kw.pop("h", w * 1080 / 1920 * it["height"] / it["width"])   # its own shape on a 9:16 canvas
    return {"type": "overlay", "overlay_id": oid, "x": kw.pop("x", it["x"]), "y": kw.pop("y", min(it["y"], 1 - h)),
            "w": w, "h": h, **kw}


def spec(**kw) -> RenderSpec:
    return RenderSpec.model_validate_json(json.dumps({"source_id": SID, "start": 0, "end": 3, **kw}))


@pytest.fixture(scope="module")
def black(tmp_path_factory):
    p = tmp_path_factory.mktemp("ov") / "black.mp4"
    ffmpeg("-f", "lavfi", "-i", "color=black:s=1920x1080:r=25:d=4", "-c:v", "libx264", "-preset", "ultrafast",
           "-pix_fmt", "yuv420p", str(p))
    return p


# ------------------------------------------------------------------ manifest

def test_manifest_is_valid():
    assert MANIFEST["categories"] == ["Action", "Media", "Fun & Retro", "Mission", "Mood", "Genres & Arenas",
                                      "Social", "Gaming"]
    packs = MANIFEST["packs"]
    assert len(packs) == 8 and len({p["id"] for p in packs}) == 8
    items = [i for p in packs for i in p["items"]]
    ids = [i["id"] for i in items]
    assert len(ids) >= 40 and len(ids) == len(set(ids))
    for p in packs:
        assert p["category"] in MANIFEST["categories"] and p["tier"] in MANIFEST["tiers"]
        assert (ROOT / "static/overlays" / p["cover"]).exists()
        for it in p["items"]:
            assert re.fullmatch(rf"{p['id']}/[a-z0-9_]+", it["id"])
            f = ROOT / "static/overlays" / it["file"]
            assert f.exists() and (ROOT / "static/overlays" / it["thumb"]).exists()
            with Image.open(f) as im:
                assert im.mode == "RGBA" and im.size == (it["width"], it["height"])
                assert (getattr(im, "n_frames", 1) > 1) == it["animated"]
            assert 0 <= it["x"] <= 1 and 0 <= it["y"] <= 1 and 0 < it["w"] <= 1
            if not it.get("stretch"):
                assert it["width"] >= 2 * it["w"] * 1080 - 1        # 2x resolution at the default size


def test_all_categories_and_tiers_used():
    assert {p["category"] for p in MANIFEST["packs"]} == set(MANIFEST["categories"])
    assert {p["tier"] for p in MANIFEST["packs"]} == {"free", "pro", "ultra"}
    assert sum(i["animated"] for p in MANIFEST["packs"] for i in p["items"]) == 3


def test_spec_starter_items_are_there():
    want = ["wanted/stars_0", "wanted/stars_5", "on_air/live", "on_air/rec", "social/subscribe", "social/like",
            "social/bell", "pointers/arrow_up", "pointers/arrow_left", "pointers/circle", "pointers/bubble_round",
            "titles/bar_slash", "titles/lower_two_tone", "hype/new", "hype/countdown", "missions/complete",
            "missions/level_up", "on_air/play_corner", "on_air/vhs_date", "comic/boom", "comic/wow",
            "comic/border_neon"]
    assert set(want) <= set(OVERLAYS)


# ------------------------------------------------------------------ validation

@pytest.mark.parametrize("oid,match", [
    ("wanted/stars_9", "unknown overlay 'wanted/stars_9'"),
    ("../../app/main", "String should match pattern"),
    ("Wanted/Stars_1", "String should match pattern"),
])
def test_bad_overlay_ids(oid, match):
    with pytest.raises(ValidationError) as e:
        spec(layers=[{"type": "overlay", "overlay_id": oid, "x": 0, "y": 0, "w": 0.2, "h": 0.1}])
    assert match in explain(e.value)


def test_locked_tiers(monkeypatch):
    monkeypatch.setattr(config, "ALL_TIERS_UNLOCKED", False)
    with pytest.raises(ValidationError) as e:
        spec(layers=[overlay("missions/complete")])
    assert "needs the ultra plan" in explain(e.value)
    spec(layers=[overlay("wanted/stars_2")])            # free packs still work


def test_overlay_becomes_an_image_layer():
    o = spec(layers=[overlay("hype/countdown"), overlay("social/bell")]).to_options(str)
    assert [l.type for l in o.layers] == ["image", "image"]
    assert o.layers[0].animated and not o.layers[1].animated
    assert o.layers[0].image_path.endswith("countdown.png")


# ------------------------------------------------------------------ renders

def chunks(lst, n):
    return [lst[i:i + n] for i in range(0, len(lst), n)]


@pytest.mark.parametrize("group", range(4))
def test_every_overlay_renders(black, tmp_path, group):
    ids = sorted(OVERLAYS)
    part = chunks(ids, 15)[group] if group < len(chunks(ids, 15)) else []
    layers = [overlay(i, x=0, y=0, w=0.3, h=0.1) if not OVERLAYS[i].get("stretch") else overlay(i, x=0, y=0, w=1, h=1)
              for i in part]
    out = tmp_path / "o.mp4"
    make_clip(str(black), str(out), spec(output={"quality": "draft"}, layers=layers).to_options(str))
    assert video_size_and_duration(out)[:2] == (720, 1280)


def test_overlay_lands_where_expected(black, tmp_path):
    # the SUBSCRIBE button is a red pill: its middle-left (the white play icon's red triangle aside) is red
    out = tmp_path / "o.mp4"
    lay = overlay("social/subscribe", x=0.2, y=0.4, w=0.6)
    make_clip(str(black), str(out), spec(layers=[lay]).to_options(str))
    f = grab_frame(out, 1, tmp_path / "f.png")
    px = f.getpixel((int(0.2 * 1080 + 0.6 * 1080 * 0.6), int((0.4 + lay["h"] * 0.2) * 1920)))
    assert px[0] > 180 and px[1] < 80 and px[2] < 80
    assert max(f.getpixel((50, 50))) < 30                 # outside the overlay: still the black video


def test_animated_overlay_changes_over_time(black, tmp_path):
    """The 3-2-1 countdown starts when its layer starts and shows a new number every second."""
    out = tmp_path / "o.mp4"
    lay = overlay("hype/countdown", x=0.3, y=0.3, w=0.4, **{"from": 1, "to": 4})
    make_clip(str(black), str(out), spec(end=4, layers=[lay]).to_options(str))
    box = (int(0.3 * 1080), int(0.3 * 1920), int(0.7 * 1080), int((0.3 + lay["h"]) * 1920))
    crop = lambda t: grab_frame(out, t, tmp_path / f"{t}.png").crop(box)   # noqa: E731
    before, three, two, one = crop(0.5), crop(1.5), crop(2.5), crop(3.5)
    assert max(max(p) for p in before.get_flattened_data()) < 30          # not shown before "from"
    lit = lambda im: sum(1 for p in im.get_flattened_data() if min(p) > 200)   # noqa: E731
    assert lit(three) > 1000 and lit(two) > 1000 and lit(one) > 1000
    assert list(three.get_flattened_data()) != list(two.get_flattened_data()) != list(one.get_flattened_data())
    assert abs(video_size_and_duration(out)[2] - 4) < 0.15             # the endless loop did not make it longer


def test_api_config_has_tier_flag():
    from fastapi.testclient import TestClient
    import app.main as main
    assert TestClient(main.app).get("/api/config").json()["overlays"]["all_tiers_unlocked"] is True
