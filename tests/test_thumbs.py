"""
Thumbnails (app/publish/thumbs.py), the 0.1 s cover and the ZIP with one folder per clip.

  - candidates: sorted by score, at least 2 s apart; a black or blurry frame is never on top;
    the frames with the (astronaut) face score a face
  - render: both sizes, exact pixel sizes, PNG + JPG, the JPG under the size limit (quality steps)
  - the cover: the clip is 0.1 s longer and starts with the thumbnail; without it the command is unchanged
  - "Export all" ZIP: a folder per clip with video.mp4, both thumbnails, metadata.json and 4 .txt files
    that respect the platform limits
A FAKE AI provider is used for the kits (no real API calls).
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import main
from app.moments import llm
from app.publish import kit as kit_mod
from app.publish import textutil as tu
from app.publish import thumbs
from conftest import ffmpeg, ffprobe_json, grab_frame
from moments_fixture import make
from test_moments import upload, wait
from test_publish import FakeLLM, write_transcript
from webcam_fixture import astro_cam_video


@pytest.fixture(scope="module")
def client():
    return TestClient(main.app)


@pytest.fixture(scope="module")
def mixed(tmp_path_factory) -> Path:
    """12 s: 0-3 s black, 3-6 s very blurry, 6-12 s sharp with a face (the astronaut webcam)."""
    d = tmp_path_factory.mktemp("thumbs")
    src = astro_cam_video(d / "astro.mp4", seconds=12)
    out = d / "mixed.mp4"
    ffmpeg("-i", str(src), "-filter_complex",
           "[0:v]split=3[a][b][c];"
           "[a]trim=0:3,setpts=PTS-STARTPTS,drawbox=c=black:t=fill[a2];"
           "[b]trim=3:6,setpts=PTS-STARTPTS,boxblur=30:5[b2];"
           "[c]trim=6:12,setpts=PTS-STARTPTS[c2];[a2][b2][c2]concat=n=3:v=1:a=0[v]",
           "-map", "[v]", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(out))
    return out


def test_candidates_best_first_never_black_or_blurry(mixed):
    c = thumbs.candidates(str(mixed), 0, 12, 1920, 1080)
    assert 3 <= len(c) <= 6
    assert [x["score"] for x in c] == sorted((x["score"] for x in c), reverse=True)
    assert all(abs(a["t"] - b["t"]) >= 2 for i, a in enumerate(c) for b in c[i + 1:])
    top = c[0]
    assert top["t"] >= 6 and not top["black"] and not top["blurry"], c
    assert top["face"] > 0.1 and top["face_box"], top                  # the astronaut photo
    black = [x for x in c if x["t"] < 3]
    assert all(x["black"] and x["score"] < 5 for x in black)
    sharp = [x for x in c if x["t"] >= 6]
    assert all(x["score"] > y["score"] for x in sharp for y in c if y["t"] < 6)


def test_jpeg_quality_steps_down_until_it_fits(tmp_path):
    import numpy as np
    png = tmp_path / "noise.png"
    Image.fromarray(np.random.default_rng(1).integers(0, 255, (720, 1280, 3), dtype=np.uint8)).save(png)
    big = thumbs.save_jpeg(png, tmp_path / "a.jpg", 50 * 1024 * 1024)
    assert big["quality"] == 92
    small = thumbs.save_jpeg(png, tmp_path / "b.jpg", 400 * 1024)
    assert small["quality"] < 92 and (tmp_path / "b.jpg").stat().st_size <= 400 * 1024
    tiny = thumbs.save_jpeg(png, tmp_path / "c.jpg", 60 * 1024)       # even quality 40 is too big -> smaller
    assert tiny["scaled"] and (tmp_path / "c.jpg").stat().st_size <= 60 * 1024


# ------------------------------------------------------------------ the API (a real clip)

@pytest.fixture(scope="module")
def clip(client, tmp_path_factory):
    sid = upload(client, make(tmp_path_factory.mktemp("thumbclip"))["path"])
    write_transcript(main.sources.folder(sid))
    r = client.post(f"/api/sources/{sid}/moments", content=json.dumps({"mode": "fast", "count": 5}))
    assert wait(client, r.json()["id"])["status"] == "done"
    ms = sorted(client.get(f"/api/sources/{sid}/moments").json()["moments"], key=lambda m: m["start"])[:2]
    for m in ms:
        client.patch(f"/api/sources/{sid}/moments/{m['id']}", content=json.dumps({"status": "accepted"}))
    return sid, ms


TEXT = {"type": "text", "lines": ["NO WAY BRO"], "font": "montserrat-900", "size": 150, "color": "#ffd400",
        "outline_color": "#000000", "outline_width": 14, "x": 0.08, "y": 0.1, "w": 0.84, "h": 0.1}


def spec(t, sizes=("1080x1920", "1280x720"), face=True):
    crops = {"1080x1920": {"x": 0.342, "y": 0, "w": 0.316, "h": 1}, "1280x720": {"x": 0, "y": 0, "w": 1, "h": 1}}
    return {"t": t, "adjust": {"brightness": 1.1, "contrast": 1.2, "saturation": 1.3},
            "sizes": {s: {"crop": crops[s], "texts": [TEXT],
                          "layers": [{"type": "overlay", "overlay_id": "pointers/arrow_right", "x": 0.1, "y": 0.5, "w": 0.3, "h": 0.15},
                                     {"type": "emoji", "emoji": "1f525", "x": 0.7, "y": 0.6, "w": 0.15, "h": 0.15 * (1080 / 1920 if s == "1080x1920" else 16 / 9)}],
                          **({"face": {"region": {"x": 0.25, "y": 0.4, "w": 0.2, "h": 0.25}, "side": "left"}} if face else {})}
                      for s in sizes}}


def job(client, r):
    assert r.status_code == 200, r.text
    j = wait(client, r.json()["id"])
    assert j["status"] == "done", j
    return j["result"]


def test_candidates_api(client, clip):
    _sid, ms = clip
    res = job(client, client.post(f"/api/clips/{ms[0]['id']}/thumbnails", content=b"{}"))
    c = res["candidates"]
    assert c and all(ms[0]["start"] <= x["t"] <= ms[0]["end"] for x in c)
    assert c[0]["url"].startswith("/api/sources/")


def test_render_both_sizes_under_the_limit(client, clip):
    sid, ms = clip
    cid = ms[0]["id"]
    res = job(client, client.post(f"/api/clips/{cid}/thumbnail/render", content=json.dumps(spec(ms[0]["start"] + 5))))
    files = {f["size"]: f for f in res["files"]}
    assert set(files) == {"1080x1920", "1280x720"}
    limit = kit_mod.limits()["thumbnail"]["jpg_max_mb"] * 1024 * 1024
    for size, f in files.items():
        w, h = map(int, size.split("x"))
        jpg = client.get(f["jpg_url"])
        png = client.get(f["png_url"])
        assert jpg.headers["content-type"] == "image/jpeg" and png.headers["content-type"] == "image/png"
        assert Image.open(io.BytesIO(jpg.content)).size == (w, h) and Image.open(io.BytesIO(png.content)).size == (w, h)
        assert len(jpg.content) <= limit
        im = Image.open(io.BytesIO(png.content)).convert("RGB")
        # the yellow thumbnail text is drawn near the top
        top = im.crop((0, 0, w, int(h * 0.3)))
        yellow = sum(1 for p in top.get_flattened_data() if p[0] > 200 and p[1] > 170 and p[2] < 90)
        assert yellow > 2000, (size, yellow)
    # the face zoom box: its white border is on the left side, bottom
    im = Image.open(io.BytesIO(client.get(files["1080x1920"]["png_url"]).content)).convert("RGB")
    left = im.crop((0, int(1920 * 0.55), 540, 1920))
    white = sum(1 for p in left.get_flattened_data() if min(p) > 235)
    assert white > 3000
    assert client.get(f"/api/clips/{cid}/thumbnail").json()["files"]
    import tempfile   # keep a copy to look at
    for size, f in files.items():
        Path(tempfile.gettempdir(), f"thumb_check_{size}.png").write_bytes(client.get(f["png_url"]).content)


def test_jpeg_limit_from_the_config(client, clip, monkeypatch):
    sid, ms = clip
    real = kit_mod.limits

    def small():
        L = real()
        L["thumbnail"]["jpg_max_mb"] = 0.06
        return L
    monkeypatch.setattr(kit_mod, "limits", small)
    res = job(client, client.post(f"/api/clips/{ms[1]['id']}/thumbnail/render",
                                  content=json.dumps(spec(ms[1]["start"] + 3, sizes=("1280x720",)))))
    assert res["files"][0]["jpg_bytes"] <= 0.06 * 1024 * 1024


@pytest.mark.parametrize("change, word", [
    (lambda s: s.update(sizes={}), "at least one"),
    (lambda s: s["sizes"].update({"640x480": s["sizes"]["1280x720"]}), "640x480"),
    (lambda s: s["sizes"]["1280x720"].update(crop={"x": 0.5, "y": 0, "w": 0.8, "h": 1}), "outside"),
    (lambda s: s["sizes"]["1280x720"].update(logo={"asset_id": "e" * 32}), "Asset"),
    (lambda s: s["adjust"].update(brightness=3), "brightness"),
    (lambda s: s.update(t=99999), "after the end"),
])
def test_bad_thumbnail_specs(client, clip, change, word):
    s = spec(10, sizes=("1280x720",))
    change(s)
    r = client.post(f"/api/clips/{clip[1][0]['id']}/thumbnail/render", content=json.dumps(s))
    assert r.status_code == 400 and word.lower() in r.json()["detail"].lower(), r.text
    assert client.get("/api/clips/000000000000/thumbnail/thumbnail_1280x720.jpg").status_code == 404
    assert client.get(f"/api/clips/{clip[1][0]['id']}/thumbnail/..%2Fmeta.json").status_code == 404


# ------------------------------------------------------------------ the cover (first 0.1 s)

def test_cover_adds_the_thumbnail_before_the_clip(client, clip, tmp_path):
    sid, ms = clip
    m = ms[0]
    base = {"source_id": sid, "start": m["start"], "end": m["start"] + 4, "output": {"format": "portrait", "quality": "draft"}}
    from app.render.spec import RenderSpec
    plain = main.render_options(RenderSpec.model_validate_json(json.dumps(base)), 360)
    assert plain.cover_path is None
    r = client.post("/api/render", content=json.dumps({**base, "cover": {"clip_id": m["id"]}}))
    assert r.status_code == 200, r.text
    jid = r.json()["id"]
    assert wait(client, jid)["status"] == "done"
    out = tmp_path / "cover.mp4"
    out.write_bytes(client.get(f"/api/jobs/{jid}/download").content)
    fmt = ffprobe_json(out)
    v = next(s for s in fmt["streams"] if s["codec_type"] == "video")
    assert float(fmt["format"]["duration"]) == pytest.approx(4.1, abs=0.06)
    assert any(s["codec_type"] == "audio" for s in fmt["streams"])
    # the first frame is the thumbnail (its yellow text near the top); at 1 s it is the video
    first = grab_frame(out, 0.0, tmp_path / "f0.png").convert("RGB")
    later = grab_frame(out, 1.0, tmp_path / "f1.png").convert("RGB")
    import numpy as np
    thumb = Image.open(main.thumbs_dir(sid, m["id"]) / "thumbnail_1080x1920.png").convert("RGB").resize(first.size)
    diff = lambda a, b: float(np.abs(np.asarray(a, np.int16) - np.asarray(b, np.int16)).mean())  # noqa: E731
    assert diff(first, thumb) < 8 < diff(later, thumb), (diff(first, thumb), diff(later, thumb))
    assert int(v["width"]) == 720 and int(v["height"]) == 1280
    # a clip without a thumbnail can't have a cover
    bad = client.post("/api/render", content=json.dumps({**base, "cover": {"clip_id": "0" * 12}}))
    assert bad.status_code == 400 and "cover" in bad.json()["detail"]


# ------------------------------------------------------------------ the ZIP: a folder per clip

def test_zip_has_a_folder_per_clip(client, clip, monkeypatch):
    sid, ms = clip
    monkeypatch.setattr(llm, "override", FakeLLM())
    for m in ms:
        job(client, client.post(f"/api/clips/{m['id']}/publish-kit", content=json.dumps({"regenerate": True})))
        # a very long title edit: the .txt files must still respect the limits
        client.patch(f"/api/clips/{m['id']}/publish-kit", content=json.dumps({"fields": {"title": {"value": "Long " * 40}}}))
    job(client, client.post(f"/api/clips/{ms[1]['id']}/thumbnail/render",
                            content=json.dumps(spec(ms[1]["start"] + 2, face=False))))
    clips = [{"clip_id": m["id"], "title": f"Clip number {i}",
              "spec": {"source_id": sid, "start": m["start"], "end": m["start"] + 3,
                       "output": {"format": "portrait", "quality": "draft"}}} for i, m in enumerate(ms, 1)]
    b = client.post("/api/exports/batch", content=json.dumps({"source_id": sid, "clips": clips})).json()
    from test_batch import wait_batch
    b = wait_batch(client, b["id"])
    assert b["status"] == "done"
    z = zipfile.ZipFile(io.BytesIO(client.get(b["zip_url"]).content))
    names = set(z.namelist())
    want = {"video.mp4", "thumbnail_1080x1920.jpg", "thumbnail_1280x720.jpg", "metadata.json",
            "youtube.txt", "instagram.txt", "tiktok.txt", "facebook.txt"}
    for i in (1, 2):
        folder = f"0{i}_clip-number-{i}/"
        assert {n[len(folder):] for n in names if n.startswith(folder)} == want, sorted(names)
        md = json.loads(z.read(folder + "metadata.json"))
        assert md["clip"]["id"] == ms[i - 1]["id"] and md["publish_kit"]["title"].startswith("Long")
        assert len(md["thumbnails"]) == 2
        L = kit_mod.limits()
        yt = z.read(folder + "youtube.txt").decode("utf-8")
        title = yt.split("\n")[1]
        assert tu.count(title) <= L["youtube"]["title_max"]
        tags = yt.split("TAGS\n")[1].strip().split(", ")
        assert tu.tags_length(tags) <= L["youtube"]["tags_total_max"]
        for plat in ("instagram", "tiktok", "facebook"):
            cap = z.read(folder + f"{plat}.txt").decode("utf-8").rstrip("\n")
            assert tu.count(cap) <= L[plat]["caption_max"]
            assert sum(w.startswith("#") for w in cap.split()) <= L[plat]["hashtags_max"]
        assert sum(w.startswith("#") for w in yt.split("TAGS")[0].split()) <= L["youtube"]["hashtags_hard_max"]
