"""RenderSpec (Pydantic): validation, conversion to ClipOptions, quality presets, graph helper."""

from __future__ import annotations

import json
import typing

import pytest
from pydantic import ValidationError

from app.config import CONSTANTS
from app.render import ClipOptions, VideoInfo, build_command, output_size
from app.render import spec as S
from app.render.graph import Graph

SID = "a" * 32
AID = "b" * 32
BASE = {"source_id": SID, "start": 1, "end": 3}
INFO = VideoInfo(width=1920, height=1080, duration=10.0, has_audio=True)


def parse(d) -> S.RenderSpec:
    return S.RenderSpec.model_validate_json(json.dumps(d))


def error(d) -> str:
    with pytest.raises(ValidationError) as e:
        parse(d)
    return S.explain(e.value)


def test_minimal_spec_gets_defaults():
    s = parse(BASE)
    assert s.output.format == "portrait" and s.output.quality == "medium"
    assert s.reframe.mode == "cover" and s.reframe.crop_pos == 0.5 and s.layers == [] and not s.mute


def test_full_spec_example_from_the_feature_doc():
    s = parse({**BASE, "output": {"format": "portrait", "quality": "medium"},
               "reframe": {"mode": "cover", "crop_pos": 0.5}, "frame": {"asset_id": AID},
               "logo": {"asset_id": AID, "pos": "top-right", "size": 0.18, "opacity": 1}, "mute": False,
               "layers": [
                   {"type": "hide", "effect": "blur", "x": 0.68, "y": 0.04, "w": 0.30, "h": 0.28, "from": None, "to": None},
                   {"type": "shape", "shape": "rounded", "x": 0.05, "y": 0.80, "w": 0.90, "h": 0.12, "fill": "#000000",
                    "opacity": 0.6, "radius": 0.3, "border": "#ffffff", "border_width": 0},
                   {"type": "image", "asset_id": AID, "x": 0.70, "y": 0.05, "w": 0.25, "h": 0.10, "opacity": 1}]})
    assert s.asset_ids() == [AID, AID, AID]
    o = s.to_options(lambda a: f"/files/{a}.png")
    assert o.frame_path == o.logo_path == f"/files/{AID}.png"
    assert [l.type for l in o.layers] == ["hide", "shape", "image"]
    assert o.layers[2].image_path == f"/files/{AID}.png" and o.layers[1].border == "#ffffff"


@pytest.mark.parametrize("bad,match", [
    ({**BASE, "source_id": "../../etc"}, "source_id: String should match pattern"),
    ({**BASE, "start": "1"}, "start: Input should be a valid number"),
    ({**BASE, "end": 1.05}, "end must be at least 0.1 s after start"),
    ({**BASE, "start": -1}, "start: Input should be greater than or equal to 0"),
    ({**BASE, "output": {"format": "vertical"}}, "output.format: Input should be"),
    ({**BASE, "output": {"quality": "ultra"}}, "output.quality: Input should be"),
    ({**BASE, "reframe": {"crop_pos": 2}}, "reframe.crop_pos: Input should be less than or equal to 1"),
    ({**BASE, "logo": {"asset_id": AID, "pos": "middle"}}, "logo.pos: Input should be"),
    ({**BASE, "logo": {"path": "C:/x.png"}}, "logo.asset_id: Field required"),
    ({**BASE, "mute": "yes"}, "mute: Input should be a valid boolean"),
    ({**BASE, "colour": 1}, "colour: Extra inputs are not permitted"),
    ({**BASE, "layers": [{"type": "text", "x": 0, "y": 0, "w": .1, "h": .1}]}, "does not match any of the expected tags"),
    ({**BASE, "layers": [{"type": "hide", "effect": "melt", "x": 0, "y": 0, "w": .1, "h": .1}]}, "layers.0.effect"),
    ({**BASE, "layers": [{"type": "shape", "shape": "star", "x": 0, "y": 0, "w": .1, "h": .1}]}, "layers.0.shape"),
    ({**BASE, "layers": [{"type": "shape", "fill": "red", "x": 0, "y": 0, "w": .1, "h": .1}]}, "layers.0.fill"),
    ({**BASE, "layers": [{"type": "shape", "fill": "#ffffff\n", "x": 0, "y": 0, "w": .1, "h": .1}]}, "layers.0.fill"),
    ({**BASE, "layers": [{"type": "shape", "border_width": 51, "x": 0, "y": 0, "w": .1, "h": .1}]}, "layers.0.border_width"),
    ({**BASE, "layers": [{"type": "hide", "x": 0, "y": 0, "w": .005, "h": .1}]}, "layers.0.w"),
    ({**BASE, "layers": [{"type": "hide", "x": .95, "y": 0, "w": .1, "h": .1}]}, "goes outside the frame"),
    ({**BASE, "layers": [{"type": "hide", "x": 0, "y": 0, "w": .1, "h": .1, "from": 5, "to": 2}]}, "'to' must be greater"),
    ({**BASE, "layers": [{"type": "image", "x": 0, "y": 0, "w": .1, "h": .1}]}, "layers.0.asset_id: Field required"),
    ({**BASE, "layers": [{"type": "image", "image_path": "/etc/passwd", "asset_id": AID,
                          "x": 0, "y": 0, "w": .1, "h": .1}]}, "image_path: Extra inputs are not permitted"),
    ({**BASE, "layers": [{"type": "hide", "x": 0, "y": 0, "w": .1, "h": .1}] * 16}, "at most 15 items"),
])
def test_bad_specs(bad, match):
    assert match in error(bad)


def test_literals_match_constants_json():
    """The Literal lists in spec.py must be the same as constants.json (the frontend's source)."""
    assert set(typing.get_args(S.Format)) == set(CONSTANTS["formats"])
    assert set(typing.get_args(S.Mode)) == set(CONSTANTS["modes"])
    assert set(typing.get_args(S.Quality)) == set(CONSTANTS["quality"])
    assert set(typing.get_args(S.LogoPos)) == set(CONSTANTS["logo_positions"])
    assert set(typing.get_args(S.HideLayer.model_fields["effect"].annotation)) == set(CONSTANTS["layers"]["hide_effects"])
    assert set(typing.get_args(S.ShapeLayer.model_fields["shape"].annotation)) == set(CONSTANTS["layers"]["shapes"])


# ------------------------------------------------------------------ same command as the old options

def test_spec_builds_the_same_command_as_old_options(tmp_path):
    s = parse({**BASE, "output": {"format": "square"}, "reframe": {"mode": "blur", "crop_pos": 0.3},
               "logo": {"asset_id": AID, "pos": "bottom-left", "size": 0.2, "opacity": 0.5}, "mute": True})
    new, _ = build_command("in.mp4", str(tmp_path / "o.mp4"), s.to_options(lambda a: "logo.png"), INFO)
    old = ClipOptions(start=1, end=3, format="square", mode="blur", crop_pos=0.3, logo_path="logo.png",
                      logo_pos="bottom-left", logo_size=0.2, logo_opacity=0.5, mute=True)
    assert new == build_command("in.mp4", str(tmp_path / "o.mp4"), old, INFO)[0]


# ------------------------------------------------------------------ quality presets

@pytest.mark.parametrize("quality,fmt,size", [
    ("draft", "portrait", (720, 1280)), ("draft", "square", (720, 720)), ("draft", "landscape", (1280, 720)),
    ("draft", "original", (1280, 720)), ("medium", "portrait", (1080, 1920)), ("high", "landscape", (1920, 1080)),
])
def test_quality_output_sizes(quality, fmt, size):
    q = CONSTANTS["quality"][quality]
    assert output_size(fmt, INFO, q["max_short_side"]) == size


def test_quality_sets_encoder(tmp_path):
    for quality, crf, preset in [("draft", "30", "ultrafast"), ("medium", "23", "veryfast"), ("high", "19", "medium")]:
        o = parse({**BASE, "output": {"quality": quality}}).to_options(str)
        cmd, _ = build_command("in.mp4", str(tmp_path / "o.mp4"), o, INFO)
        assert cmd[cmd.index("-crf") + 1] == crf and cmd[cmd.index("-preset") + 1] == preset


def test_small_source_is_not_upscaled_by_draft():
    small = VideoInfo(width=640, height=360, duration=5, has_audio=False)
    assert output_size("original", small, 720) == (640, 360)


# ------------------------------------------------------------------ graph helper

def test_graph_labels():
    g = Graph()
    a = g.add("0:v", "scale=10:10")
    b, c = g.add(a, "split=2", out=["x", "y"])
    g.add([b, c], "overlay", out="out")
    assert g.render() == "[0:v]scale=10:10[s1];[s1]split=2[x][y];[x][y]overlay[out]"
    assert len(g) == 3
