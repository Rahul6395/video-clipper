"""Chunked upload (create, chunks in any order, resume, complete), frames, file streaming, assets."""

from __future__ import annotations

import io
import json
import random

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import app.main as main


@pytest.fixture(scope="module")
def client():
    return TestClient(main.app)


def create(client, name, size):
    return client.post("/api/sources", content=json.dumps({"filename": name, "size": size}))


def upload(client, data: bytes, name="clip.mp4", order=None) -> str:
    """Upload bytes in chunks (optionally in a given chunk order). Returns the source id."""
    r = create(client, name, len(data))
    assert r.status_code == 200, r.text
    meta = r.json()
    cs = meta["chunk_size"]
    for i in order or range(meta["total_chunks"]):
        r = client.put(f"/api/sources/{meta['id']}/chunk?index={i}", content=data[i * cs:(i + 1) * cs])
        assert r.status_code == 200, r.text
    return meta["id"]


# ------------------------------------------------------------------ upload

def test_chunks_in_random_order_then_complete(client, assets):
    data = assets["landscape"].read_bytes()
    meta = create(client, "a.mp4", len(data)).json()
    assert meta["chunk_size"] == 1024 * 1024 and meta["total_chunks"] == -(-len(data) // (1024 * 1024))
    assert meta["total_chunks"] >= 2, "test video should need several chunks"
    order = list(range(meta["total_chunks"]))
    random.Random(1).shuffle(order)
    sid = upload(client, data, order=order)
    r = client.post(f"/api/sources/{sid}/complete")
    assert r.status_code == 200, r.text
    info = r.json()
    assert (info["width"], info["height"], info["has_audio"]) == (1920, 1080, True)
    assert abs(info["duration"] - 10) < 0.2 and abs(info["fps"] - 30) < 0.01
    # the stored file is byte-identical to the original
    stored = main.sources.root / sid / "source.mp4"
    assert stored.read_bytes() == data


def test_resume_lists_received_chunks(client, assets):
    data = assets["landscape"].read_bytes()
    meta = create(client, "b.mp4", len(data)).json()
    sid, cs, n = meta["id"], meta["chunk_size"], meta["total_chunks"]
    client.put(f"/api/sources/{sid}/chunk?index=0", content=data[:cs])
    client.put(f"/api/sources/{sid}/chunk?index={n - 1}", content=data[(n - 1) * cs:])
    status = client.get(f"/api/sources/{sid}").json()
    assert status["received"] == [0, n - 1] and status["status"] == "uploading"
    # complete too early -> clear error
    r = client.post(f"/api/sources/{sid}/complete")
    assert r.status_code == 400 and "missing chunks" in r.json()["detail"]
    # "resume": send only what is missing, sending one chunk twice is fine
    for i in range(n):
        if i not in status["received"] or i == 0:
            client.put(f"/api/sources/{sid}/chunk?index={i}", content=data[i * cs:(i + 1) * cs])
    assert client.post(f"/api/sources/{sid}/complete").status_code == 200
    assert main.sources.get(sid)["received_bytes"] == len(data)


@pytest.mark.parametrize("body,match", [
    ({"filename": "x.exe", "size": 10}, "not allowed"),
    ({"filename": "x.mp4", "size": 0}, "size"),
    ({"filename": "x.mp4", "size": 11 * 1024 ** 3}, "too big"),
    ({"filename": "x.mp4"}, "size"),
    ({"filename": "x.mp4", "size": "10"}, "size"),
    ({"filename": "x.mp4", "size": 10, "extra": 1}, "extra"),
])
def test_create_rejects_bad_requests(client, body, match):
    r = client.post("/api/sources", content=json.dumps(body))
    assert r.status_code == 400 and match.lower() in r.json()["detail"].lower()


def test_create_rejects_invalid_json(client):
    r = client.post("/api/sources", content=b"{nope")
    assert r.status_code == 400 and "json" in r.json()["detail"].lower()


def test_bad_chunks(client):
    meta = create(client, "c.mp4", 3 * 1024 * 1024 + 10).json()
    sid = meta["id"]
    assert client.put(f"/api/sources/{sid}/chunk?index=9", content=b"x").status_code == 400      # no such chunk
    r = client.put(f"/api/sources/{sid}/chunk?index=0", content=b"x" * 10)                      # too short
    assert r.status_code == 400 and "must be" in r.json()["detail"]
    r = client.put(f"/api/sources/{sid}/chunk?index=3", content=b"x" * 11)                      # last chunk too long
    assert r.status_code == 400
    assert client.put(f"/api/sources/{sid}/chunk?index=3", content=b"x" * 10).status_code == 200  # last chunk ok


def test_unknown_or_unsafe_ids(client):
    assert client.get("/api/sources/" + "0" * 32).status_code == 404
    assert client.get("/api/sources/..%2F..%2Fapp").status_code == 404
    assert client.put("/api/sources/abc/chunk?index=0", content=b"x").status_code == 404


def test_not_a_video_fails_on_complete(client):
    data = b"this is not a video" * 1000
    sid = upload(client, data, "fake.mp4")
    r = client.post(f"/api/sources/{sid}/complete")
    assert r.status_code == 400 and "video" in r.json()["detail"].lower()


# ------------------------------------------------------------------ frames + file

@pytest.fixture(scope="module")
def ready_source(client, assets):
    sid = upload(client, assets["landscape"].read_bytes(), "ready.mp4")
    assert client.post(f"/api/sources/{sid}/complete").status_code == 200
    return sid


def test_frame_jpg_and_cache(client, ready_source):
    r = client.get(f"/api/sources/{ready_source}/frame?t=2.04&w=320")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    im = Image.open(io.BytesIO(r.content))
    assert im.size == (320, 180)
    cached = main.sources.root / ready_source / "frames" / "2.0_320.jpg"   # t rounded to 0.1 s
    assert cached.exists()
    # the very end of the video still gives a frame
    assert client.get(f"/api/sources/{ready_source}/frame?t=9999&w=160").status_code == 200


def test_frame_needs_a_finished_upload(client):
    sid = create(client, "d.mp4", 100).json()["id"]
    r = client.get(f"/api/sources/{sid}/frame?t=1")
    assert r.status_code == 400 and "not uploaded completely" in r.json()["detail"]


def test_file_supports_range_requests(client, ready_source, assets):
    r = client.get(f"/api/sources/{ready_source}/file", headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and len(r.content) == 100
    assert r.content == assets["landscape"].read_bytes()[:100]


# ------------------------------------------------------------------ assets

def test_asset_upload_and_get(client, assets):
    r = client.post("/api/assets", files={"file": ("sticker.png", assets["png"].read_bytes(), "image/png")})
    assert r.status_code == 200, r.text
    a = r.json()
    assert (a["width"], a["height"], a["filename"]) == (200, 200, "sticker.png")
    got = client.get(f"/api/assets/{a['asset_id']}")
    assert got.status_code == 200 and got.content == assets["png"].read_bytes()


@pytest.mark.parametrize("name,data,status,match", [
    ("a.gif", b"GIF89a", 400, "not allowed"),
    ("a.png", b"not an image", 400, "not a valid"),
    ("a.png", b"\x89PNG" + b"0" * (10 * 1024 * 1024), 400, "larger than 10 MB"),
])
def test_asset_rejects(client, name, data, status, match):
    r = client.post("/api/assets", files={"file": (name, data, "image/png")})
    assert r.status_code == status and match in r.json()["detail"]


def test_unknown_asset(client):
    assert client.get("/api/assets/" + "f" * 32).status_code == 404
    assert client.get("/api/assets/nope").status_code == 404


def test_config_is_the_shared_constants_file(client):
    c = client.get("/api/config").json()
    assert c["formats"]["portrait"]["size"] == [1080, 1920]
    assert set(c["quality"]) == {"draft", "medium", "high"}
    assert c["upload"]["chunk_size"] == 1024 * 1024 and c["upload"]["max_bytes"] == 10 * 1024 ** 3


def test_parallel_chunks_and_frames_never_fail(client, assets, ready_source):
    """Many chunk uploads + frame requests at the same time (the browser does this) -> no errors."""
    from concurrent.futures import ThreadPoolExecutor
    data = assets["landscape"].read_bytes()
    meta = create(client, "parallel.mp4", len(data)).json()
    cs = meta["chunk_size"]
    jobs = [("chunk", i) for i in range(meta["total_chunks"])] + [("frame", t) for t in range(0, 10)]

    def run(job):
        kind, n = job
        if kind == "chunk":
            return client.put(f"/api/sources/{meta['id']}/chunk?index={n}", content=data[n * cs:(n + 1) * cs]).status_code
        return client.get(f"/api/sources/{ready_source}/frame?t={n}.3&w=96").status_code

    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(run, jobs))
    assert codes == [200] * len(jobs)
    assert client.post(f"/api/sources/{meta['id']}/complete").status_code == 200
