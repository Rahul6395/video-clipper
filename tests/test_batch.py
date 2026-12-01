"""
Auto Clips Part B: clips from accepted moments, captions from the cached transcript, batch export.

On the 6-minute test video (tests/moments_fixture.py):
  - accept 2 moments -> POST /api/exports/batch -> 2 MP4s with the right lengths + a ZIP
  - file names from the title (01_….mp4), Hindi letters kept
  - the captions come from the cached transcript.json: /transcript and /transcribe never call the
    transcription provider (the test makes it fail if it is called)
  - bad specs are a 400 that names the clip, and nothing starts
"""

from __future__ import annotations

import io
import json
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main
from app.batch import file_names, slug
from conftest import ffprobe_json
from moments_fixture import make
from test_moments import upload, wait

FONT = "montserrat-900"


@pytest.fixture(scope="module")
def client():
    return TestClient(main.app)


@pytest.fixture(scope="module")
def source(client, tmp_path_factory):
    fx = make(tmp_path_factory.mktemp("batch"))
    sid = upload(client, fx["path"])
    write_transcript(main.sources.folder(sid), 360.0)
    return sid


def write_transcript(folder: Path, duration: float) -> list[dict]:
    """A finished whole-video transcript, as Smart mode leaves it: word i = 'w<i>' at i * 0.6 s."""
    words = [{"text": f"w{i}", "start": round(i * 0.6, 3), "end": round(i * 0.6 + 0.4, 3), "prob": 0.9}
             for i in range(int(duration / 0.6))]
    doc = {"complete": True, "model": "small", "requested_language": "en", "language": "en",
           "duration": duration, "words": words}
    (folder / "transcript.json").write_text(json.dumps(doc), encoding="utf-8")
    return words


@pytest.fixture
def no_transcription(monkeypatch):
    """Any real transcription now fails the test."""
    from app.captions import providers

    def boom(*a, **k):
        raise AssertionError("the transcription provider was called")
    monkeypatch.setattr(providers, "get_provider", boom)


def accepted_two(client, sid) -> list[dict]:
    r = client.post(f"/api/sources/{sid}/moments", content=json.dumps({"mode": "fast", "count": 5}))
    assert r.status_code == 200, r.text
    assert wait(client, r.json()["id"])["status"] == "done"
    moments = sorted(client.get(f"/api/sources/{sid}/moments").json()["moments"], key=lambda m: m["start"])[:2]
    for m in moments:
        r = client.patch(f"/api/sources/{sid}/moments/{m['id']}", content=json.dumps({"status": "accepted"}))
        assert r.status_code == 200 and r.json()["status"] == "accepted"
    return moments


def captions_from(words: list[dict]) -> dict:
    """What the browser sends: the words grouped 3 per caption, one line each."""
    chunks = [words[i:i + 3] for i in range(0, len(words), 3)]
    return {"style": {"font": FONT, "size": 60},
            "chunks": [{"start": c[0]["start"], "end": c[-1]["end"],
                        "lines": [[{"text": w["text"], "start": w["start"], "end": w["end"]} for w in c]]}
                       for c in chunks]}


def spec(sid, m, words=None) -> dict:
    s = {"source_id": sid, "start": m["start"], "end": m["end"], "output": {"format": "portrait", "quality": "draft"}}
    if words:
        s["captions"] = captions_from(words)
    return s


def wait_batch(client, bid, limit=600) -> dict:
    t = time.time()
    while time.time() - t < limit:
        b = client.get(f"/api/exports/batch/{bid}").json()
        if b["status"] != "running":
            return b
        time.sleep(0.5)
    pytest.fail("the batch did not finish")


# ------------------------------------------------------------------ captions from the transcript

def test_transcript_endpoint_cuts_the_clip(client, source, no_transcription):
    r = client.get(f"/api/sources/{source}/transcript?start=60&end=70")
    assert r.status_code == 200
    words = r.json()["words"]
    assert words and all(w["end"] > 60 and w["start"] < 70 for w in words)
    assert len(client.get(f"/api/sources/{source}/transcript").json()["words"]) == 600
    assert client.get(f"/api/sources/{source}/transcript?start=70&end=60").status_code == 400


def test_transcribe_reuses_the_cached_transcript(client, source, no_transcription):
    r = client.post(f"/api/sources/{source}/transcribe", content=json.dumps({"start": 100, "end": 112, "model": "small"}))
    assert r.status_code == 200, r.text
    j = wait(client, r.json()["id"])
    assert j["status"] == "done", j
    res = j["result"]
    assert res["from_transcript"] is True and res["language"] == "en"
    assert res["words"] and all(w["end"] > 100 and w["start"] < 112 for w in res["words"])
    # source-video times (the renderer shifts them by the clip start), exactly as in transcript.json
    # (w166 = 99.6-100.0 ends exactly at the clip start, so it is not in the clip)
    assert res["words"][0] == {"text": "w167", "start": 100.2, "end": 100.6, "prob": 0.9}


def test_no_transcript_is_404(client, tmp_path):
    from moments_fixture import make as mk
    sid = upload(client, mk(tmp_path)["path"])
    assert client.get(f"/api/sources/{sid}/transcript").status_code == 404


# ------------------------------------------------------------------ batch export

def test_export_two_accepted_moments(client, source, no_transcription):
    moments = accepted_two(client, source)
    clips = []
    for m in moments:
        words = client.get(f"/api/sources/{source}/transcript?start={m['start']}&end={m['end']}").json()["words"]
        clips.append({"clip_id": m["id"], "title": m["title"], "spec": spec(source, m, words)})
    clips[0]["title"] = "No way he did THAT!!"
    r = client.post("/api/exports/batch", content=json.dumps({"source_id": source, "clips": clips}))
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["total"] == 2 and b["items"][0]["name"] == "01_no-way-he-did-that.mp4"
    assert b["items"][1]["name"].startswith("02_")
    b = wait_batch(client, b["id"])
    assert b["status"] == "done", b
    assert b["zip_url"]

    # each MP4 separately, with the right length and name
    for it, m in zip(b["items"], moments):
        r = client.get(it["url"])
        assert r.status_code == 200 and r.headers["content-type"] == "video/mp4"
        assert it["name"] in r.headers["content-disposition"]
        f = Path(main.batches.get(b["id"]).folder) / f"check_{it['n']}.mp4"
        f.write_bytes(r.content)
        dur = float(ffprobe_json(f)["format"]["duration"])
        assert dur == pytest.approx(m["end"] - m["start"], abs=0.2), (it["name"], dur)

    # Download all: the ZIP has both, in order
    r = client.get(b["zip_url"])
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    # one folder per clip (01_no-way-he-did-that/video.mp4 + metadata.json; no kit / thumbnail here)
    folders = [it["name"][:-4] for it in b["items"]]
    assert [n for n in z.namelist() if n.endswith(".mp4")] == [f"{f}/video.mp4" for f in folders]
    assert all(z.getinfo(f"{f}/video.mp4").file_size > 10_000 for f in folders)
    assert all(f"{f}/metadata.json" in z.namelist() for f in folders)


def test_a_failed_clip_is_listed_in_errors_txt(client, source, monkeypatch):
    m = accepted_two(client, source)[0]
    from app import jobs as jobs_mod

    real = jobs_mod.make_clip
    calls = []

    def flaky(src, out, opts, **kw):
        calls.append(1)
        if len(calls) == 2:
            raise jobs_mod.ClipError("ffmpeg failed (test)")
        return real(src, out, opts, **kw)
    monkeypatch.setattr(jobs_mod, "make_clip", flaky)
    short = {**m, "end": m["start"] + 2}
    clips = [{"clip_id": "a1", "title": "ok", "spec": spec(source, short)},
             {"clip_id": "a2", "title": "bad", "spec": spec(source, {**short, "start": short["start"] + 3, "end": short["end"] + 3})}]
    b = wait_batch(client, client.post("/api/exports/batch", content=json.dumps({"source_id": source, "clips": clips})).json()["id"])
    assert b["status"] == "partial" and b["done"] == 1 and b["failed"] == 1
    z = zipfile.ZipFile(io.BytesIO(client.get(b["zip_url"]).content))
    assert len([n for n in z.namelist() if n.endswith(".mp4")]) == 1
    assert "ffmpeg failed (test)" in z.read("errors.txt").decode()


@pytest.mark.parametrize("change, words", [
    (lambda c: c[1]["spec"].update(end=c[1]["spec"]["start"]), "Clip 2 (second)"),
    (lambda c: c[1]["spec"]["output"].update(format="tiktok"), "Clip 2 (second)"),
    (lambda c: c[0]["spec"].update(source_id="0" * 32), "Clip 1 (first): its spec is for another video"),
    (lambda c: c[1]["spec"].update(logo={"asset_id": "f" * 32}), "Clip 2 (second): Asset"),
    (lambda c: c[1].update(clip_id=c[0]["clip_id"]), "twice"),
    (lambda c: c[1].update(clip_id="../x"), "clip_id"),
    (lambda c: c[1].update(extra=1), "extra"),
])
def test_bad_batch_is_400_and_starts_nothing(client, source, change, words):
    m = {"start": 10, "end": 20}
    clips = [{"clip_id": "c1", "title": "first", "spec": spec(source, m)},
             {"clip_id": "c2", "title": "second", "spec": spec(source, {"start": 30, "end": 40})}]
    change(clips)
    before = len(main.jobs._jobs)
    r = client.post("/api/exports/batch", content=json.dumps({"source_id": source, "clips": clips}))
    assert r.status_code == 400, r.text
    assert words.lower() in r.json()["detail"].lower(), r.json()["detail"]
    assert len(main.jobs._jobs) == before


def test_batch_body_errors(client, source):
    assert client.post("/api/exports/batch", content=json.dumps({"source_id": source, "clips": []})).status_code == 400
    r = client.post("/api/exports/batch", content=json.dumps({"source_id": "nope", "clips": [
        {"clip_id": "x", "spec": {}}]}))
    assert r.status_code == 400 and "source_id" in r.json()["detail"]
    assert client.post("/api/exports/batch", content=b"not json").status_code == 400
    assert client.get("/api/exports/batch/" + "0" * 32).status_code == 404
    assert client.get("/api/exports/batch/xyz/zip").status_code == 404


def test_file_names():
    assert slug("No way he did THAT!!") == "no-way-he-did-that"
    assert slug("भाई क्या शॉट है") == "भाई-क्या-शॉट-है"     # vowel signs stay
    assert slug("🔥🔥🔥", 190) == "clip-3-10"
    assert slug('a/b\\c:d*e?f"g<h>i|j') == "a-b-c-d-e-f-g-h-i-j"
    assert len(slug("word " * 40)) <= 50 and not slug("word " * 40).endswith("-")
    names = file_names([("Same", 0)] * 12)
    assert names[0] == "01_same.mp4" and names[11] == "12_same.mp4" and len(set(names)) == 12



def test_web_files_are_never_stale(client):
    """The JS modules must be checked again by the browser (an old cached module breaks the page)."""
    for path in ("/", "/js/main.js", "/css/app.css"):
        r = client.get(path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache", path
        assert client.get(path, headers={"If-None-Match": r.headers["etag"]}).status_code == 304 if "etag" in r.headers else True



def test_page_loads_versioned_js_and_css(client):
    """index.html points at /v/<version>/js/main.js: new files -> new addresses, never a stale mix."""
    import re
    html = client.get("/").text
    m = re.search(r'src="/v/([0-9a-f]{12})/js/main\.js"', html)
    assert m and f'href="/v/{m.group(1)}/css/app.css"' in html
    r = client.get(f"/v/{m.group(1)}/js/steps/texts.js")
    assert r.status_code == 200 and "export const BASE" in r.text
    assert r.headers["content-type"].startswith("text/javascript") and "immutable" in r.headers["cache-control"]
    assert client.get(f"/v/{m.group(1)}/../app/main.py").status_code == 404
    assert client.get(f"/v/{m.group(1)}/index.html").status_code == 404
    assert client.get("/v/nothex/js/main.js").status_code == 404
