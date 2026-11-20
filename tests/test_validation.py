"""Strict validation of the layers JSON: parse_layers() directly, and the API's 400 answers."""

from __future__ import annotations

import io
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.clipper import ClipError, parse_layers

HIDE = {"type": "hide", "effect": "blur", "x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}
SHAPE = {"type": "shape", "shape": "rect", "x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2, "fill": "#112233"}
IMAGE = {"type": "image", "image": "layer_image_0", "x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}


def bad(layers, match, images=None):
    with pytest.raises(ClipError, match=match):
        parse_layers(layers if isinstance(layers, str) else json.dumps(layers), images or {})


# ------------------------------------------------------------------ parse_layers

def test_valid_layers_parse():
    out = parse_layers(json.dumps([HIDE, SHAPE, IMAGE]), {"layer_image_0": "x.png"})
    assert [l.type for l in out] == ["hide", "shape", "image"]
    assert out[2].image_path == "x.png"


def test_empty_or_missing_layers_is_fine():
    assert parse_layers(None) == [] and parse_layers("") == [] and parse_layers("[]") == []


def test_invalid_json():
    bad("[{", "not valid JSON")


def test_not_a_list():
    bad({"type": "hide"}, "must be a JSON array")


def test_too_many_layers():
    bad([HIDE] * 16, "Too many layers: 16")
    assert len(parse_layers(json.dumps([HIDE] * 15))) == 15


@pytest.mark.parametrize("layer,match", [
    ({**HIDE, "type": "text"}, "unknown type 'text'"),
    ({**HIDE, "effect": "mosaic"}, "unknown effect 'mosaic'"),
    ({**SHAPE, "shape": "star"}, "unknown shape 'star'"),
    ({**HIDE, "x": -0.1}, "'x' must be between"),
    ({**HIDE, "y": 1.5}, "'y' must be between"),
    ({**HIDE, "w": 0.005}, "'w' must be between 0.01"),
    ({**HIDE, "h": 0}, "'h' must be between 0.01"),
    ({**HIDE, "x": 0.9, "w": 0.2}, "goes outside the frame"),
    ({**HIDE, "x": "0.1"}, "'x' must be a number"),
    ({**HIDE, "x": True}, "'x' must be a number"),
    ({k: v for k, v in HIDE.items() if k != "w"}, "'w' is required"),
    ({**HIDE, "from": -1}, "'from' must be between"),
    ({**HIDE, "from": 5, "to": 3}, "'to' must be greater than 'from'"),
    ({**SHAPE, "opacity": 1.2}, "'opacity' must be between"),
    ({**SHAPE, "radius": 2}, "'radius' must be between"),
    ({**SHAPE, "border_width": 51}, "'border_width' must be between"),
    ({**SHAPE, "fill": "red"}, "'fill' must be a colour"),
    ({**SHAPE, "fill": "#fff"}, "'fill' must be a colour"),
    ({**SHAPE, "fill": "#ffffff\n"}, "'fill' must be a colour"),
    ({**SHAPE, "fill": "#ffffff:enable=0"}, "'fill' must be a colour"),
    ({**SHAPE, "border": "#12345g"}, "'border' must be a colour"),
    ({**HIDE, "effect": "solid", "fill": "white"}, "'fill' must be a colour"),
    ({**IMAGE}, "image file 'layer_image_0' is missing"),
    ({**IMAGE, "image": None}, "'image' is required"),
    ("not an object", "must be an object"),
])
def test_bad_layer(layer, match):
    bad([layer], match)


def test_error_message_names_the_layer():
    bad([HIDE, {**SHAPE, "fill": "nope"}], r"Layer 2 \(shape\)")


# ------------------------------------------------------------------ API

@pytest.fixture
def client(monkeypatch, tmp_path):
    """Test client whose jobs are captured instead of being run."""
    submitted = []

    def fake_submit(job_id, folder, src, opts, after=None):
        submitted.append(SimpleNamespace(folder=folder, src=src, opts=opts))
        return SimpleNamespace(id=job_id)

    monkeypatch.setattr(main.jobs, "submit", fake_submit)
    monkeypatch.setattr(main.jobs, "storage", tmp_path / "storage")
    c = TestClient(main.app)
    c.submitted = submitted
    yield c
    for s in submitted:
        shutil.rmtree(s.folder, ignore_errors=True)


def post(client, layers=None, files=None, **fields):
    data = {"start": "1", "end": "3", **fields}
    if layers is not None:
        data["layers"] = layers if isinstance(layers, str) else json.dumps(layers)
    up = {"video": ("in.mp4", b"not really a video", "video/mp4"), **(files or {})}
    return client.post("/api/clip", data=data, files=up)


def png_bytes(path: Path) -> bytes:
    return path.read_bytes()


def test_api_old_request_without_layers_still_works(client):
    r = post(client, format="square", mode="fit", mute="true")
    assert r.status_code == 200, r.text
    opts = client.submitted[0].opts
    assert opts.layers == [] and opts.format == "square" and opts.mode == "fit" and opts.mute


def test_api_accepts_layers_and_saves_images(client, assets):
    r = post(client, [HIDE, SHAPE, IMAGE],
             files={"layer_image_0": ("sticker.png", png_bytes(assets["png"]), "image/png")})
    assert r.status_code == 200, r.text
    layers = client.submitted[0].opts.layers
    assert [l.type for l in layers] == ["hide", "shape", "image"]
    # layer images are now kept in the asset store (storage/assets/<id>/asset.png)
    img = Path(layers[2].image_path)
    assert img.exists() and img.name == "asset.png" and img.parent.parent == main.assets.root


def test_api_two_images(client, assets):
    l2 = {**IMAGE, "image": "layer_image_1"}
    r = post(client, [IMAGE, l2], files={
        "layer_image_0": ("a.png", png_bytes(assets["png"]), "image/png"),
        "layer_image_1": ("b.png", png_bytes(assets["png"]), "image/png")})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("layers,match", [
    ("[{oops", "not valid JSON"),
    ([HIDE] * 16, "Too many layers"),
    ([{**HIDE, "type": "blob"}], "unknown type"),
    ([{**HIDE, "effect": "melt"}], "unknown effect"),
    ([{**SHAPE, "shape": "hexagon"}], "unknown shape"),
    ([{**HIDE, "w": 0.001}], "'w' must be between"),
    ([{**SHAPE, "fill": "#GGGGGG"}], "must be a colour"),
    ([IMAGE], "image file 'layer_image_0' is missing"),
])
def test_api_rejects_bad_layers(client, layers, match):
    r = post(client, layers)
    assert r.status_code == 400
    assert match in r.json()["detail"]
    assert not client.submitted


def test_api_rejects_image_type_outside_whitelist(client):
    r = post(client, [IMAGE], files={"layer_image_0": ("anim.gif", b"GIF89a....", "image/gif")})
    assert r.status_code == 400 and "not allowed" in r.json()["detail"]


def test_api_rejects_fake_image(client):
    r = post(client, [IMAGE], files={"layer_image_0": ("fake.png", b"this is text", "image/png")})
    assert r.status_code == 400 and "not a valid" in r.json()["detail"]


def test_api_rejects_image_over_10_mb(client):
    big = io.BytesIO(b"\x89PNG" + b"0" * (10 * 1024 * 1024))
    r = post(client, [IMAGE], files={"layer_image_0": ("big.png", big, "image/png")})
    assert r.status_code == 400 and "larger than 10 MB" in r.json()["detail"]


def test_api_failed_request_leaves_no_files(client, tmp_path):
    before = (set(main.sources.root.iterdir()), set(main.assets.root.iterdir()))
    post(client, [IMAGE], files={"layer_image_0": ("fake.png", b"text", "image/png")})
    storage = tmp_path / "storage"
    assert not storage.exists() or not any(storage.iterdir())
    # the video saved as a source and any assets are removed again too
    assert (set(main.sources.root.iterdir()), set(main.assets.root.iterdir())) == before
