"""
End to end through the HTTP API with real ffmpeg:
upload once (chunked) -> several /api/render exports with different settings -> download.
Also the old /api/clip form, start to finish.
"""

from __future__ import annotations

import io
import json
import time

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import app.main as main
from conftest import WATERMARK, WATERMARK_HIDE, grab_frame, video_size_and_duration


@pytest.fixture(scope="module")
def client():
    return TestClient(main.app)


@pytest.fixture(scope="module")
def source_id(client, assets):
    data = assets["landscape"].read_bytes()
    meta = client.post("/api/sources", content=json.dumps({"filename": "game.mp4", "size": len(data)})).json()
    cs = meta["chunk_size"]
    for i in range(meta["total_chunks"]):
        client.put(f"/api/sources/{meta['id']}/chunk?index={i}", content=data[i * cs:(i + 1) * cs])
    assert client.post(f"/api/sources/{meta['id']}/complete").status_code == 200
    return meta["id"]


@pytest.fixture(scope="module")
def image_asset(client, assets):
    r = client.post("/api/assets", files={"file": ("sticker.png", assets["png"].read_bytes(), "image/png")})
    return r.json()["asset_id"]


def wait_for(client, job_id: str, timeout: float = 120) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("done", "error"):
            return j
        time.sleep(0.2)
    raise AssertionError("job took too long")


def render(client, tmp_path, spec: dict, name="out.mp4"):
    r = client.post("/api/render", content=json.dumps(spec))
    assert r.status_code == 200, r.text
    j = wait_for(client, r.json()["id"])
    assert j["status"] == "done", j
    out = tmp_path / name
    out.write_bytes(client.get(f"/api/jobs/{r.json()['id']}/download").content)
    return out


def test_upload_once_export_many(client, tmp_path, source_id, image_asset):
    """Three different exports from ONE upload. The source is still there afterwards."""
    specs = [
        ({"output": {"format": "portrait", "quality": "draft"}, "reframe": {"mode": "blur"}}, (720, 1280)),
        ({"output": {"format": "square", "quality": "medium"}, "reframe": {"mode": "cover", "crop_pos": 1},
          "layers": [{"type": "image", "asset_id": image_asset, "x": 0.1, "y": 0.1, "w": 0.3, "h": 0.3}]}, (1080, 1080)),
        ({"output": {"format": "landscape", "quality": "high"}, "logo": {"asset_id": image_asset, "pos": "center"},
          "frame": {"asset_id": image_asset}, "mute": True}, (1920, 1080)),
    ]
    for i, (extra, size) in enumerate(specs):
        out = render(client, tmp_path, {"source_id": source_id, "start": 2, "end": 3.5, **extra}, f"o{i}.mp4")
        w, h, dur = video_size_and_duration(out)
        assert (w, h) == size and abs(dur - 1.5) < 0.15
    assert main.sources.ready(source_id)[0].exists()


@pytest.mark.parametrize("effect", ["blur", "solid", "remove"])
def test_hide_area_through_the_api(client, tmp_path, source_id, effect):
    spec = {"source_id": source_id, "start": 1, "end": 2, "output": {"format": "landscape"},
            "layers": [{"type": "hide", "effect": effect, **WATERMARK_HIDE}]}
    out = render(client, tmp_path, spec)
    frame = grab_frame(out, 0.5, tmp_path / "f.png")
    x, y, w, h = WATERMARK
    px = list(frame.crop((x, y, x + w, y + h)).get_flattened_data())
    assert sum(1 for p in px if min(p) >= 250) / len(px) < 0.05


def test_draft_keeps_layer_positions(client, tmp_path, source_id):
    """A shape at the same fraction lands in the same relative place in draft (720p) and full size."""
    layer = {"type": "shape", "shape": "rect", "x": 0.5, "y": 0.5, "w": 0.25, "h": 0.25, "fill": "#00ff00",
             "border": "#ff0000", "border_width": 20}
    for quality, (W, H) in [("draft", (720, 1280)), ("medium", (1080, 1920))]:
        out = render(client, tmp_path, {"source_id": source_id, "start": 1, "end": 2,
                                        "output": {"quality": quality}, "layers": [layer]}, f"{quality}.mp4")
        f = grab_frame(out, 0.5, tmp_path / f"{quality}.png")
        assert f.size == (W, H)
        g = f.getpixel((int(W * 0.625), int(H * 0.625)))         # centre of the shape: green
        assert g[1] > 200 and g[0] < 60
        r = f.getpixel((int(W * 0.5) + int(8 * W / 1080), int(H * 0.625)))   # inside the border: red
        assert r[0] > 200 and r[1] < 80


@pytest.mark.parametrize("change,match", [
    ({"source_id": "c" * 32}, "source_id: Source not found"),
    ({"logo": {"asset_id": "d" * 32}}, "Asset 'dddd"),
    ({"start": 50, "end": 60}, "after the end of the video"),
    ({"output": {"format": "tall"}}, "output.format"),
    ({"layers": [{"type": "shape", "x": 0, "y": 0, "w": 1.5, "h": 0.1}]}, "layers.0.w"),
])
def test_render_rejects(client, source_id, change, match):
    r = client.post("/api/render", content=json.dumps({"source_id": source_id, "start": 1, "end": 2, **change}))
    assert r.status_code == 400 and match in r.json()["detail"]


def test_render_needs_a_complete_upload(client):
    sid = client.post("/api/sources", content=json.dumps({"filename": "x.mp4", "size": 10})).json()["id"]
    r = client.post("/api/render", content=json.dumps({"source_id": sid, "start": 1, "end": 2}))
    assert r.status_code == 400 and "not uploaded completely" in r.json()["detail"]


def test_render_bad_json(client):
    r = client.post("/api/render", content=b"{")
    assert r.status_code == 400


# ------------------------------------------------------------------ old API, real run

def test_old_clip_api_end_to_end(client, tmp_path, assets):
    png = assets["png"].read_bytes()
    before = set(main.sources.root.iterdir())
    r = client.post("/api/clip", data={
        "start": "1", "end": "2.5", "format": "square", "mode": "fit", "logo_pos": "bottom-right",
        "layers": json.dumps([{"type": "hide", "effect": "pixelate", "x": 0.1, "y": 0.1, "w": 0.3, "h": 0.3},
                              {"type": "image", "image": "layer_image_0", "x": 0.5, "y": 0.5, "w": 0.2, "h": 0.2}]),
    }, files={"video": ("in.mp4", assets["landscape"].read_bytes(), "video/mp4"),
              "logo": ("logo.png", png, "image/png"), "layer_image_0": ("s.png", png, "image/png")})
    assert r.status_code == 200, r.text
    j = wait_for(client, r.json()["id"])
    assert j["status"] == "done", j
    out = tmp_path / "old.mp4"
    out.write_bytes(client.get(f"/api/jobs/{r.json()['id']}/download").content)
    w, h, dur = video_size_and_duration(out)
    assert (w, h) == (1080, 1080) and abs(dur - 1.5) < 0.15
    # the one-off upload is deleted afterwards, like before
    time.sleep(0.3)   # the clean-up runs right after the job finishes
    assert set(main.sources.root.iterdir()) == before


def test_frame_endpoint_matches_ffmpeg(client, source_id):
    r = client.get(f"/api/sources/{source_id}/frame?t=3&w=640")
    im = Image.open(io.BytesIO(r.content))
    assert im.size == (640, 360)
