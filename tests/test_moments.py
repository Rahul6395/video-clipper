"""
Auto Clips (find the best moments) on a 6-minute test video with 3 loud bursts (1:00, 3:10, 5:00)
and hype words near 3:10 (tests/moments_fixture.py).

  - Fast mode: every burst is inside a moment, 50-60 s, no overlaps, cut at quiet points, cached
  - Smart mode: real transcript (tiny model) + a FAKE AI provider (no real API calls)
  - AI answers that are broken / too slow fall back to the signal score
  - API: accept / reject / undo are saved + logged, bad lengths and settings are 400
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import main
from app.moments import llm, scoring, service, signals, text_signals
from app.moments.llm import rank as rank_mod
from moments_fixture import BURSTS, HYPE_AT, make


@pytest.fixture(scope="module")
def fx(tmp_path_factory):
    return make(tmp_path_factory.mktemp("moments"))


@pytest.fixture(scope="module")
def client():
    return TestClient(main.app)


def upload(client, path: Path) -> str:
    data = path.read_bytes()
    meta = client.post("/api/sources", content=json.dumps({"filename": path.name, "size": len(data)})).json()
    cs = meta["chunk_size"]
    for i in range(meta["total_chunks"]):
        client.put(f"/api/sources/{meta['id']}/chunk?index={i}", content=data[i * cs:(i + 1) * cs])
    assert client.post(f"/api/sources/{meta['id']}/complete").status_code == 200
    return meta["id"]


def wait(client, job_id: str, limit: float = 900) -> dict:
    t = time.time()
    while time.time() - t < limit:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("done", "error"):
            return j
        time.sleep(0.2)
    pytest.fail("the job did not finish")


def run(client, sid: str, **settings) -> dict:
    r = client.post(f"/api/sources/{sid}/moments", content=json.dumps(settings))
    assert r.status_code == 200, r.text
    j = wait(client, r.json()["id"])
    assert j["status"] == "done", j
    return client.get(f"/api/sources/{sid}/moments").json()


@pytest.fixture(scope="module")
def fast_source(client, fx):
    return upload(client, fx["path"])


def folder(sid: str) -> Path:
    return main.sources.folder(sid)


class FakeLLM:
    """Answers like a real model: every candidate gets a score (high if the transcript has 'god')."""
    name, model, paid = "fake", "fake-1", False

    def __init__(self, mode="ok", delay=0.0):
        self.mode, self.delay, self.calls = mode, delay, 0

    def complete(self, system, user, timeout):
        import re
        self.calls += 1
        time.sleep(self.delay)
        if self.mode == "broken":
            return '{"moments": [{"id": "x", "score": "very high"'      # cut off, not JSON
        if self.mode == "wrong":
            return json.dumps({"moments": [{"id": "x", "score": 500}]})  # wrong fields
        out = []
        for block in user.split("### Candidate ")[1:]:
            mid, a, b = re.match(r"id=(\w+)\s+start=([\d.]+)\s+end=([\d.]+)", block).groups()
            out.append({"id": mid, "score": 95 if "god" in block.lower() else 10, "title": f"AI {mid[:4]}",
                        "hook": "You won't believe this", "reason": "Big reaction", "start": float(a) + 1,
                        "end": float(b) + 1, "hashtags": ["gaming", "#WOW", "no way", "#wow"]})
        return "Here you go:\n```json\n" + json.dumps({"moments": out}) + "\n```"


@pytest.fixture
def fake_llm():
    def use(p):
        llm.override = p
        return p
    yield use
    llm.override = None


# ------------------------------------------------------------------ Fast mode

def test_fast_mode_finds_the_bursts(client, fast_source):
    doc = run(client, fast_source, mode="fast", count=10, min_len=50, max_len=60)
    ms = doc["moments"]
    assert doc["mode_used"] == "fast" and doc["curve"]["values"]
    for b in BURSTS:   # every loud burst is inside a moment
        assert any(m["start"] <= b and b + 1 <= m["end"] for m in ms), (b, [(m["start"], m["end"]) for m in ms])
    for m in ms:
        assert 50 - 0.05 <= m["end"] - m["start"] <= 60 + 0.05
        assert m["status"] == "pending" and m["signals"] and 0 <= m["score"] <= 100
    s = sorted(ms, key=lambda m: m["start"])
    for a, b in zip(s, s[1:]):   # no overlaps, at least 10 s apart
        assert b["start"] - a["end"] >= 10 - 0.01
    # the burst moments are the best ones
    top3 = sorted(ms, key=lambda m: -m["score"])[:3]
    assert all(any(m["start"] <= b <= m["end"] for m in top3) for b in BURSTS)


def test_fast_mode_cuts_at_quiet_points(client, fast_source):
    doc = client.get(f"/api/sources/{fast_source}/moments").json()
    sig = signals.load(folder(fast_source), doc["duration"])
    quiet = scoring.quiet_threshold(sig["rms_db"])
    for m in doc["moments"]:
        assert m["snapped"]["start"] == "silence" and m["snapped"]["end"] == "silence"
        for t in (m["start"], m["end"]):
            assert sig["rms_db"][int(t / signals.STEP)] < quiet, (m["start"], m["end"], t)


def test_second_run_uses_the_cache(client, fast_source, monkeypatch):
    sig_file = folder(fast_source) / "signals.json"
    mtime = sig_file.stat().st_mtime_ns

    def no_ffmpeg(*a, **k):
        raise AssertionError("the signals were computed again")
    monkeypatch.setattr(signals, "compute", no_ffmpeg)
    monkeypatch.setattr(signals, "_popen", no_ffmpeg)
    t = time.time()
    doc = run(client, fast_source, mode="fast", count=5)
    assert time.time() - t < 3, "a cached run should take well under 3 s"
    assert sig_file.stat().st_mtime_ns == mtime and doc["moments"]


def test_search_range(client, fast_source):
    doc = run(client, fast_source, mode="fast", count=5, range_start=150, range_end=260)
    new = [m for m in doc["moments"] if m["status"] == "pending"]
    assert new and all(150 <= m["start"] and m["end"] <= 260 for m in new)
    assert any(m["start"] <= 190 <= m["end"] for m in new)
    r = client.post(f"/api/sources/{fast_source}/moments", content=json.dumps({"range_start": 100, "range_end": 130}))
    assert r.status_code == 400 and "shorter than the minimum clip length" in r.json()["detail"]


# ------------------------------------------------------------------ API: decisions

def test_accept_reject_undo_saved_and_logged(client, fast_source):
    doc = run(client, fast_source, mode="fast", count=10)
    a, b = doc["moments"][0], doc["moments"][1]
    fb = main.moment_store.feedback_file
    before = fb.read_text(encoding="utf-8").count("\n") if fb.exists() else 0
    url = f"/api/sources/{fast_source}/moments"
    assert client.patch(f"{url}/{a['id']}", content=json.dumps({"status": "accepted"})).json()["status"] == "accepted"
    assert client.patch(f"{url}/{b['id']}", content=json.dumps({"status": "rejected"})).json()["status"] == "rejected"
    got = {m["id"]: m["status"] for m in client.get(url).json()["moments"]}
    assert got[a["id"]] == "accepted" and got[b["id"]] == "rejected"
    # undo = back to pending
    assert client.patch(f"{url}/{b['id']}", content=json.dumps({"status": "pending"})).json()["status"] == "pending"
    assert {m["id"]: m["status"] for m in client.get(url).json()["moments"]}[b["id"]] == "pending"
    lines = [json.loads(x) for x in fb.read_text(encoding="utf-8").splitlines()][before:]
    assert [(x["moment_id"], x["from"], x["to"]) for x in lines] == [
        (a["id"], "pending", "accepted"), (b["id"], "pending", "rejected"), (b["id"], "rejected", "pending")]
    assert all(x["signals"] and "loud" in x["signals"] and x["content_type"] == "gaming" for x in lines)
    # moments.json on disk has it too
    on_disk = json.loads((folder(fast_source) / "moments.json").read_text(encoding="utf-8"))
    assert {m["id"]: m["status"] for m in on_disk["moments"]}[a["id"]] == "accepted"


def test_patch_times_and_bad_lengths(client, fast_source):
    url = f"/api/sources/{fast_source}/moments"
    m = client.get(url).json()["moments"][0]
    ok = client.patch(f"{url}/{m['id']}", content=json.dumps({"start": m["start"] + 1, "end": m["start"] + 56}))
    assert ok.status_code == 200 and abs(ok.json()["end"] - ok.json()["start"] - 55) < 0.01
    for start, end in ((m["start"], m["start"] + 70), (m["start"], m["start"] + 30)):
        r = client.patch(f"{url}/{m['id']}", content=json.dumps({"start": start, "end": end}))
        assert r.status_code == 400 and "must be 50–60 s long" in r.json()["detail"], r.text
    bad = [({"status": "maybe"}, "status"), ({}, "at least one"), ({"start": "1"}, "start"), ({"foo": 1}, "foo")]
    for body, word in bad:
        r = client.patch(f"{url}/{m['id']}", content=json.dumps(body))
        assert r.status_code == 400 and word in r.json()["detail"], (body, r.text)
    assert client.patch(f"{url}/0123456789ab", content='{"status": "accepted"}').status_code == 404
    assert client.patch(f"{url}/NOT-AN-ID", content='{"status": "accepted"}').status_code == 404


@pytest.mark.parametrize("body, word", [
    ({"min_len": 10}, "min_len"), ({"max_len": 120}, "max_len"), ({"count": 7}, "count"),
    ({"min_len": 70, "max_len": 60}, "min_len must not be more"), ({"mode": "turbo"}, "mode"),
    ({"content_type": "cooking"}, "content_type"), ({"language": "English"}, "language"), ({"speed": 1}, "speed"),
    ({"range_start": 100, "range_end": 50}, "range_end"),
])
def test_bad_settings_are_400(client, fast_source, body, word):
    r = client.post(f"/api/sources/{fast_source}/moments", content=json.dumps(body))
    assert r.status_code == 400 and word in r.json()["detail"], r.text


def test_add_manual_and_find_more(client, fast_source):
    url = f"/api/sources/{fast_source}/moments"
    before = client.get(url).json()["moments"]
    r = client.post(f"{url}/add", content=json.dumps({"start": 240, "end": 295}))
    assert r.status_code == 200, r.text
    m = r.json()
    assert m["source"] == "manual" and m["signal_score"] is not None
    assert client.post(f"{url}/add", content=json.dumps({"start": 0, "end": 20})).status_code == 400
    j = wait(client, client.post(f"{url}/more", content="{}").json()["id"])
    assert j["status"] == "done", j
    after = client.get(url).json()["moments"]
    old_ids = {x["id"] for x in before} | {m["id"]}
    new = [x for x in after if x["id"] not in old_ids]
    for n in new:   # the new ones never overlap what was there (also not the rejected areas)
        assert all(n["end"] <= o["start"] or n["start"] >= o["end"] for o in after if o["id"] in old_ids)


def test_unknown_source(client):
    assert client.get("/api/sources/" + "0" * 32 + "/moments").status_code == 404
    assert client.post("/api/sources/" + "0" * 32 + "/moments", content="{}").status_code == 404


def test_llm_info_never_shows_a_key(client, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("LLM_API_KEY", "sk-secret-123")
    r = client.get("/api/moments/llm?count=10&max_len=60").json()
    assert r["provider"] == "anthropic" and r["paid"] and r["model"] == "claude-opus-5-5"
    assert r["estimate"]["candidates"] == 30 and r["estimate"]["cost_usd"] > 0
    assert "sk-secret" not in json.dumps(r)


# ------------------------------------------------------------------ AI ranking (fake provider)

def cands():
    return [{"id": "aaa", "start": 10.0, "end": 65.0}, {"id": "bbb", "start": 100.0, "end": 155.0}]


WORDS = [{"text": "Oh", "start": 12.0, "end": 12.2}, {"text": "my", "start": 12.2, "end": 12.4},
         {"text": "god!", "start": 12.4, "end": 12.8}, {"text": "Calm", "start": 101.0, "end": 101.4},
         {"text": "talk.", "start": 101.4, "end": 101.8}]


def do_rank(provider, tmp_path, **kw):
    return rank_mod.rank(cands(), WORDS, provider, tmp_path, content_type="gaming", language="en",
                         min_len=50, max_len=60, duration=360, **kw)


def test_rank_validates_and_moves_times(tmp_path):
    res, note = do_rank(FakeLLM(), tmp_path)
    assert note is None and set(res) == {"aaa", "bbb"}
    assert res["aaa"]["score"] == 95 and res["bbb"]["score"] == 10
    assert res["aaa"]["start"] == 11.0 and res["aaa"]["end"] == 66.0 and res["aaa"]["moved"]
    assert res["aaa"]["hashtags"] == ["#gaming", "#WOW", "#noway"]   # cleaned, no duplicates
    # cached: asking again does not call the provider
    p = FakeLLM()
    assert do_rank(p, tmp_path)[0] == res and p.calls == 0


@pytest.mark.parametrize("provider, why", [(FakeLLM("broken"), "JSON"), (FakeLLM("wrong"), "wrong fields"),
                                           (FakeLLM(delay=3), "did not answer within")])
def test_rank_falls_back(tmp_path, provider, why):
    t = time.time()
    res, note = do_rank(provider, tmp_path, timeout=0.5)
    assert res == {} and "using the signal score" in note and why in note, note
    assert time.time() - t < 3.5


def test_rank_rejects_bad_times(tmp_path):
    class Far(FakeLLM):
        def complete(self, system, user, timeout):
            return json.dumps({"moments": [{"id": "aaa", "score": 80, "title": "t", "start": 40, "end": 95},
                                           {"id": "bbb", "score": 70, "title": "t", "start": 100, "end": 190}]})
    res, note = do_rank(Far(), tmp_path)
    assert (res["aaa"]["start"], res["aaa"]["end"]) == (10.0, 65.0)     # moved > 10 s: kept ours
    assert (res["bbb"]["start"], res["bbb"]["end"]) == (100.0, 155.0)   # too long: kept ours


# ------------------------------------------------------------------ Smart mode (real transcript, fake AI)

@pytest.fixture(scope="module")
def smart_source(client, fx):
    if not fx["has_speech"]:
        pytest.skip("The test speech is made with the Windows voice (System.Speech); not available on this system")
    if not service.transcription_available():
        pytest.skip("faster-whisper is not installed")
    return upload(client, fx["path"])


def run_smart(client, sid):
    r = client.post(f"/api/sources/{sid}/moments", content=json.dumps(
        {"mode": "smart", "count": 5, "model": "tiny", "language": "en"}))
    assert r.status_code == 200, r.text
    j = wait(client, r.json()["id"])
    if j["status"] == "error" and "download" in (j["error"] or "").lower():
        pytest.skip(f"The tiny model could not be downloaded: {j['error']}")
    assert j["status"] == "done", j
    return client.get(f"/api/sources/{sid}/moments").json()


def test_smart_mode_with_fake_ai(client, smart_source, fake_llm):
    fake = fake_llm(FakeLLM())
    doc = run_smart(client, smart_source)
    assert doc["mode_used"] == "smart" and doc["ai"] == "ok" and doc["note"] is None
    tr = json.loads((folder(smart_source) / "transcript.json").read_text(encoding="utf-8"))
    text = " ".join(w["text"] for w in tr["words"]).lower()
    assert "god" in text and "way" in text and "bro" in text
    hype = [(tr["words"][i]["start"], p) for i, p in text_signals.find_hype(tr["words"])]
    near = {p for t, p in hype if HYPE_AT - 1 <= t <= BURSTS[1]}
    assert {"oh my god", "no way", "bro"} <= near, hype
    W = scoring.load_weights()["mix"]
    hype_m = next(m for m in doc["moments"] if m["start"] <= HYPE_AT + 1 and m["end"] >= BURSTS[1])
    for m in doc["moments"]:
        assert m["ai"] == "ok" and m["ai_score"] in (95, 10) and m["title"].startswith("AI ")
        want = round((W["signal"] * m["signal_score"] + W["ai"] * m["ai_score"]) / (W["signal"] + W["ai"]))
        assert m["score"] == want
        assert 50 - 0.05 <= m["end"] - m["start"] <= 60 + 0.05
    assert hype_m["ai_score"] == 95 and hype_m["hook"] == "You won't believe this"
    assert "god" in hype_m["text"].lower()
    assert fake.calls >= 1


def test_smart_mode_ai_failure_falls_back(client, smart_source, fake_llm):
    import shutil
    shutil.rmtree(folder(smart_source) / "llm_cache", ignore_errors=True)
    fake_llm(FakeLLM("broken"))
    t = time.time()
    doc = run_smart(client, smart_source)
    assert time.time() - t < 30, "the transcript must come from the cache"
    assert doc["ai"] == "fallback" and "using the signal score" in doc["note"]
    for m in doc["moments"]:
        assert m["ai_score"] is None and m["score"] == m["signal_score"] and m["ai"] == "fallback"


def test_bins_cover_the_video(fx):
    sig = signals.compute(str(fx["path"]), 360.0, True)
    assert all(len(v) == 720 for v in sig.values())
    loud = [int(b / signals.STEP) + 2 for b in BURSTS]
    assert all(sig["rms_db"][i] > -20 for i in loud) and float(np.median(sig["rms_db"])) < -40
