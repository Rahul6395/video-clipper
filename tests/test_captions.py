"""Phase 6: captions – transcription (real speech), ASS generation, SRT/VTT, validation, burn-in, endpoints."""

from __future__ import annotations

import json
import platform
import re
import shutil
import subprocess
import time

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

import app.main as main
from app.config import ROOT
from app.library import FONTS
from app.render import make_clip
from app.render.captions import CapChunk, CaptionsItem, CapWord, build_captions_ass
from app.render.spec import RenderSpec, explain
from app.captions.subtitles import to_srt, to_vtt
from conftest import ffmpeg, grab_frame, video_size_and_duration

SID = "a" * 32
SENTENCE = "Hello world. This is a test of the video captions. The quick brown fox jumps over the lazy dog."


def item(chunks, **kw) -> CaptionsItem:
    f = FONTS["montserrat-900"]
    return CaptionsItem(family=f["family"], ratio=f["ratio"], asc=f["asc"], desc=f["desc"], size=80, chunks=chunks, **kw)


def chunk(start, words_and_times, lines=1):
    ws = [CapWord(t, a, b) for t, a, b in words_and_times]
    per = -(-len(ws) // lines)
    return CapChunk(start, words_and_times[-1][2], [ws[i:i + per] for i in range(0, len(ws), per)])


def events(ass):
    return [l for l in ass.splitlines() if l.startswith("Dialogue")]


# ------------------------------------------------------------------ the browser's caption logic (Node)

def test_captions_core_js_with_node():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed")
    r = subprocess.run([node, "--test", str(ROOT / "tests/js/captions_core.test.mjs")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
    assert re.search(r"# fail 0", r.stdout)


# ------------------------------------------------------------------ ASS

def test_highlight_one_event_per_word_and_line():
    c = chunk(10.0, [("Hello", 10.2, 10.5), ("big", 10.5, 10.8), ("world", 10.8, 11.4)])
    ass = build_captions_ass(item([c], mode="highlight", anim="pop"), 1080, 1920, 1.0, clip_start=10.0, clip_dur=5)
    ev = events(ass)
    # 0-0.2 s nothing highlighted, then one event per word
    assert [e.split(",")[1:3] for e in ev] == [["0:00:00.00", "0:00:00.20"], ["0:00:00.20", "0:00:00.50"],
                                               ["0:00:00.50", "0:00:00.80"], ["0:00:00.80", "0:00:01.40"]]
    assert "\\c&H0000D4FF" not in ev[0]                              # before the first word: no active colour
    assert "{\\c&H0000D4FF\\fscx100\\fscy100\\t(0,90,\\fscx118" in ev[2] and ev[2].count("\\c&H0000D4FF") == 1
    assert ev[2].endswith("Hello {\\c&H0000D4FF\\fscx100\\fscy100\\t(0,90,\\fscx118\\fscy118)\\t(90,180,\\fscx100\\fscy100)}big{\\r} world")


def test_two_lines_are_stacked():
    c = chunk(0, [("one", 0, .5), ("two", .5, 1), ("three", 1, 1.5), ("four", 1.5, 2)], lines=2)
    ass = build_captions_ass(item([c], mode="plain", y=0.5, line_height=1.2), 1080, 1920, 1.0, 0, 5)
    ys = [float(re.search(r"\\pos\([\d.]+,([\d.]+)\)", e).group(1)) for e in events(ass)]
    assert len(ys) == 2 and abs((ys[1] - ys[0]) - 1.2 * 80) < 0.2    # one line pitch apart
    assert abs((ys[0] + ys[1]) / 2 - 960) < 1                         # centred on y = 0.5


def test_karaoke_kf_tags():
    c = chunk(5, [("sing", 5.1, 5.6), ("along", 5.8, 6.4)])
    ev = events(build_captions_ass(item([c], mode="karaoke", color="#ffffff", active_color="#00ffff"), 1080, 1920, 1, 5, 5))
    assert len(ev) == 1 and ev[0].endswith("{\\k10}{\\kf50}sing {\\k20}{\\kf60}along")
    style = next(l for l in build_captions_ass(item([c], mode="karaoke", active_color="#00ffff"), 1080, 1920, 1, 5, 5).splitlines() if l.startswith("Style:"))
    assert style.split(",")[3] == "&H00FFFF00" and style.split(",")[4] == "&H00FFFFFF"   # primary = fill, secondary = not said


def test_boxed_uses_borderstyle_3():
    c = chunk(0, [("box", 0, 1)])
    style = next(l for l in build_captions_ass(item([c], box_color="#000000", box_opacity=0.5, box_padding=12), 1080, 1920, 1, 0, 5).splitlines()
                 if l.startswith("Style:")).split(",")
    assert style[15] == "3" and style[16] == "12.00" and style[5] == "&H80000000"


def test_escaping_and_times_outside_the_clip():
    cs = [chunk(0, [("before", 0, 1)]), chunk(2, [("{\\an1}x", 2, 3)]), chunk(9, [("after", 9, 10)])]
    ev = events(build_captions_ass(item(cs, mode="plain"), 1080, 1920, 1, clip_start=1.5, clip_dur=3))
    assert len(ev) == 1 and ev[0].endswith("\\{\\\u2060an1\\}x")   # the user's braces are text, not ASS codes


def test_draft_scales_sizes():
    a = build_captions_ass(item([chunk(0, [("x", 0, 1)])], outline_width=6), 720, 1280, 2 / 3, 0, 5)
    style = next(l for l in a.splitlines() if l.startswith("Style:")).split(",")
    assert abs(float(style[2]) - 80 * 2 / 3 * FONTS["montserrat-900"]["ratio"]) < 0.02 and style[16] == "4.00"


# ------------------------------------------------------------------ SRT / VTT

CHUNKS = [{"start": 10.0, "end": 11.5, "lines": [[{"text": "Hello", "start": 10, "end": 10.5}, {"text": "world", "start": 10.5, "end": 11}]]},
          {"start": 11.5, "end": 13.25, "lines": [[{"text": "two", "start": 11.5, "end": 12}], [{"text": "lines -->", "start": 12, "end": 13}]]},
          {"start": 40, "end": 41, "lines": [[{"text": "outside", "start": 40, "end": 41}]]}]


def test_srt_format():
    assert to_srt(CHUNKS, 10.0, 20.0) == ("1\n00:00:00,000 --> 00:00:01,500\nHello world\n\n"
                                          "2\n00:00:01,500 --> 00:00:03,250\ntwo\nlines -->\n")


def test_vtt_format():
    v = to_vtt(CHUNKS, 10.0, 20.0)
    assert v.startswith("WEBVTT\n\n00:00:00.000 --> 00:00:01.500\nHello world\n")
    assert "lines →" in v and "outside" not in v


def test_export_endpoint():
    c = TestClient(main.app)
    r = c.post("/api/captions/export", content=json.dumps({"format": "srt", "start": 10, "end": 20, "chunks": CHUNKS}))
    assert r.status_code == 200 and r.text.startswith("1\n00:00:00,000") and "captions.srt" in r.headers["content-disposition"]
    bad = c.post("/api/captions/export", content=json.dumps({"format": "srt", "start": 0, "end": 5,
                                                              "chunks": [{"start": 2, "end": 1, "lines": [[{"text": "x", "start": 0, "end": 1}]]}]}))
    assert bad.status_code == 400 and "end after it starts" in bad.json()["detail"]


# ------------------------------------------------------------------ validation

def spec(**kw):
    return RenderSpec.model_validate_json(json.dumps({"source_id": SID, "start": 0, "end": 3, **kw}))


@pytest.mark.parametrize("captions,match", [
    ({"style": {"font": "comic"}, "chunks": []}, "unknown font"),
    ({"style": {"font": "anton", "mode": "rainbow"}, "chunks": []}, "captions.style.mode"),
    ({"style": {"font": "anton", "anim": "spin"}, "chunks": []}, "captions.style.anim"),
    ({"style": {"font": "anton"}, "chunks": [{"start": 1, "end": 2, "lines": []}]}, "at least 1 item"),
    ({"style": {"font": "anton"}, "chunks": [{"start": 1, "end": 2, "lines": [[{"text": "", "start": 1, "end": 2}]]}]}, "at least 1 character"),
    ({"style": {"font": "anton", "box": {"padding": 99}}, "chunks": []}, "captions.style.box.padding"),
])
def test_bad_captions(captions, match):
    with pytest.raises(ValidationError) as e:
        spec(captions=captions)
    assert match in explain(e.value)


def test_emoji_removed_from_caption_words():
    o = spec(captions={"style": {"font": "anton"}, "chunks": [{"start": 0, "end": 1, "lines": [[
        {"text": "GG", "start": 0, "end": .5}, {"text": "🔥", "start": .5, "end": 1}]]}]}).to_options(str)
    assert [w.text for w in o.captions.chunks[0].lines[0]] == ["GG"]


# ------------------------------------------------------------------ burn-in renders

@pytest.fixture(scope="module")
def black(tmp_path_factory):
    p = tmp_path_factory.mktemp("cap") / "black.mp4"
    ffmpeg("-f", "lavfi", "-i", "color=black:s=1920x1080:r=25:d=4", "-c:v", "libx264", "-preset", "ultrafast",
           "-pix_fmt", "yuv420p", str(p))
    return p


PRESETS = {
    "bold_pop": {"font": "montserrat-900", "size": 80, "mode": "highlight", "anim": "pop", "active_color": "#ffd400",
                 "shadow": {"distance": 5}},
    "karaoke": {"font": "poppins-800", "size": 64, "mode": "karaoke", "active_color": "#22d3ee"},
    "boxed": {"font": "poppins-700", "size": 56, "mode": "highlight", "outline_width": 0, "box": {"padding": 14}},
    "minimal": {"font": "poppins-700", "size": 44, "mode": "plain", "y": 0.88},
    "hindi": {"font": "noto-devanagari-700", "size": 70, "mode": "highlight", "anim": "bounce"},
}


@pytest.mark.parametrize("name", PRESETS)
def test_burn_in_each_style(black, tmp_path, name):
    text = ["नमस्ते", "दुनिया", "कैसे", "हो"] if name == "hindi" else ["THIS", "IS", "A", "TEST"]
    chunks = [{"start": 0.2 + i * 0.8, "end": 1.0 + i * 0.8, "lines": [[{"text": t, "start": 0.2 + i * 0.8, "end": 1.0 + i * 0.8}]]}
              for i, t in enumerate(text)]
    out = tmp_path / "o.mp4"
    make_clip(str(black), str(out), spec(end=4, output={"format": "portrait", "quality": "draft"},
                                         captions={"style": PRESETS[name], "chunks": chunks}).to_options(str))
    assert video_size_and_duration(out)[:2] == (720, 1280)
    f = grab_frame(out, 0.6, tmp_path / "f.png")
    lit = sum(1 for p in f.get_flattened_data() if max(p) > 150)
    assert lit > 200                                                   # the caption is really drawn


def test_active_word_is_coloured(black, tmp_path):
    chunks = [{"start": 0, "end": 3, "lines": [[{"text": "AAA", "start": 0.1, "end": 1}, {"text": "BBB", "start": 1.5, "end": 2.5}]]}]
    out = tmp_path / "o.mp4"
    make_clip(str(black), str(out), spec(output={"format": "landscape"}, captions={
        "style": {"font": "anton", "size": 120, "mode": "highlight", "color": "#ffffff", "active_color": "#ff0000",
                  "outline_width": 0, "y": 0.5}, "chunks": chunks}).to_options(str))
    red = lambda t: sum(1 for p in grab_frame(out, t, tmp_path / f"{t}.png").get_flattened_data() if p[0] > 180 and p[1] < 80)   # noqa: E731
    left_red = lambda t: sum(1 for p in grab_frame(out, t, tmp_path / f"L{t}.png").crop((0, 0, 960, 1080)).get_flattened_data()   # noqa: E731
                             if p[0] > 180 and p[1] < 80)
    assert left_red(0.5) > 500 and left_red(2.0) == 0 and red(2.0) > 500   # "AAA" red first, then "BBB"


# ------------------------------------------------------------------ real speech -> words

@pytest.fixture(scope="module")
def speech_video(tmp_path_factory):
    if platform.system() != "Windows":
        pytest.skip("The speech file is made with the Windows voice (System.Speech); not available on this system")
    d = tmp_path_factory.mktemp("speech")
    wav, mp4 = d / "speech.wav", d / "speech.mp4"
    ps = (f"Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          f"$s.SetOutputToWaveFile('{wav}'); $s.Speak('{SENTENCE}'); $s.Dispose()")
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=120)
    if r.returncode != 0 or not wav.exists():
        pytest.skip(f"Windows speech is not available: {r.stderr[:200]}")
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=640x360:r=25", "-i", str(wav), "-shortest", "-c:v", "libx264",
           "-preset", "ultrafast", "-c:a", "aac", str(mp4))
    return mp4


def test_transcribe_real_speech(speech_video, tmp_path):
    from app.captions.transcribe import transcribe_clip
    from app.render import probe
    info = probe(str(speech_video))
    try:
        res = transcribe_clip(str(speech_video), info.duration, True, 0, info.duration, "en", "tiny", tmp_path)
    except Exception as e:   # first run needs internet for the model
        if "download" in str(e).lower() or "connect" in str(e).lower():
            pytest.skip(f"The tiny model could not be downloaded: {e}")
        raise
    text = " ".join(w["text"] for w in res["words"]).lower()
    for want in ("hello", "world", "test", "video", "quick", "brown", "fox", "lazy", "dog"):
        assert want in text, f"'{want}' missing in: {text}"
    times = [(w["start"], w["end"]) for w in res["words"]]
    assert all(a <= b for a, b in times) and all(times[i][0] <= times[i + 1][0] for i in range(len(times) - 1))
    assert res["language"] == "en" and all(0 <= w["prob"] <= 1 for w in res["words"])
    # second time: from the cache
    t = time.time()
    assert transcribe_clip(str(speech_video), info.duration, True, 0, info.duration, "en", "tiny", tmp_path) == res
    assert time.time() - t < 0.5


def test_transcribe_endpoint(speech_video):
    c = TestClient(main.app)
    data = speech_video.read_bytes()
    meta = c.post("/api/sources", content=json.dumps({"filename": "speech.mp4", "size": len(data)})).json()
    cs = meta["chunk_size"]
    for i in range(meta["total_chunks"]):
        c.put(f"/api/sources/{meta['id']}/chunk?index={i}", content=data[i * cs:(i + 1) * cs])
    dur = c.post(f"/api/sources/{meta['id']}/complete").json()["duration"]
    r = c.post(f"/api/sources/{meta['id']}/transcribe",
               content=json.dumps({"start": 0, "end": dur, "language": "en", "model": "tiny"}))
    assert r.status_code == 200, r.text
    for _ in range(300):
        j = c.get(f"/api/jobs/{r.json()['id']}").json()
        if j["status"] in ("done", "error"):
            break
        time.sleep(0.3)
    assert j["status"] == "done", j
    assert "fox" in " ".join(w["text"] for w in j["result"]["words"]).lower()
    for body, match in [({"start": 0, "end": 0.2, "model": "tiny"}, "too short"),
                        ({"start": 0, "end": dur, "model": "huge"}, "model"),
                        ({"start": 0, "end": dur, "language": "english"}, "language")]:
        bad = c.post(f"/api/sources/{meta['id']}/transcribe", content=json.dumps(body))
        assert bad.status_code == 400 and match in bad.json()["detail"]
