"""
Auto Clips Part B in a real browser (Playwright + Chromium), on the 6-minute test video:
Smart mode (with a cached transcript) -> accept 2 moments -> Adjust shows 2 clips with captions
from the transcript -> AI hook toggle -> Apply to all -> Export all -> 2 MP4 links + the ZIP.

The transcript.json is written into the server's storage before the analysis, like a finished
Smart run leaves it, so no transcription runs (and none is needed for the clips' captions).
Skipped when Playwright or its Chromium is not installed.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

from moments_fixture import make  # noqa: E402
from test_batch import write_transcript  # noqa: E402
from test_browser import ROOT, browser, free_port  # noqa: E402,F401  (fixture: Chromium)


@pytest.fixture(scope="module")
def server():
    """The app in its own process, with a storage folder this test can see."""
    port, storage = free_port(), tempfile.mkdtemp(prefix="clipper_clips_")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
                            cwd=ROOT, env={**os.environ, "CLIPPER_STORAGE": storage},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(url + "/api/config", timeout=1)
            break
        except OSError:
            time.sleep(0.2)
    else:
        proc.kill()
        pytest.fail("the server did not start")
    yield url, Path(storage)
    proc.kill()
    proc.wait()


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    return make(tmp_path_factory.mktemp("clips_browser"))["path"]


def project(page, sid):
    return page.evaluate("(sid) => JSON.parse(localStorage.getItem(`vc:project:${sid}`)).project", sid)


def saved(page, sid, cond: str):
    """Wait until the autosaved project (p) makes cond true (the autosave runs 400 ms after a change)."""
    page.wait_for_function(f"(() => {{ const r = JSON.parse(localStorage.getItem('vc:project:{sid}'));"
                           f" const p = r && r.project; return !!p && ({cond}); }})()", timeout=15000)


def looks(p) -> dict:
    """clip id -> its look (the active clip's look is the top level of the project)."""
    out = {}
    for cid, it in p["clips"]["items"].items():
        out[cid] = {k: p.get(k) for k in ("texts", "captions", "mute", "output")} if cid == p["clips"]["active"] else it["look"]
    return out


def test_clips_and_export_all(server, browser, video):  # noqa: F811
    url, storage = server
    page = browser.new_page(viewport={"width": 1500, "height": 1000})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(url)
    page.set_input_files("#fileInput", str(video))
    page.wait_for_function("document.body.innerText.includes('Uploaded —')", timeout=60000)
    sid = page.evaluate("JSON.parse(localStorage.getItem('vc:recent'))[0].id")
    write_transcript(storage / "sources" / sid, 360.0)      # = a finished Smart transcription

    page.click("#nextBtn")                                   # -> Moments
    page.wait_for_selector("#autoCard:not(.hidden)")
    page.click("#amFind")
    page.wait_for_selector("#amSettings:not(.hidden)")
    page.click("#amMode label:has-text('Smart')")
    page.click("#amCount label:has-text('5')")
    page.click("#amRun")
    page.wait_for_selector("#amCards .am-card", timeout=120000)
    doc = json.load(urllib.request.urlopen(f"{url}/api/sources/{sid}/moments"))
    assert doc["mode_used"] == "smart", doc.get("note")

    # accept the first two cards (A = accept, then it moves to the next card)
    page.click("#amCards .am-card >> nth=0")
    page.keyboard.press("a")
    page.keyboard.press("a")
    page.wait_for_function("document.querySelectorAll('#amCards .am-card.accepted').length === 2")
    saved(page, sid, "Object.keys(p.clips?.items || {}).length === 2")
    p = project(page, sid)
    ids = sorted((i for i, m in p["moments"]["items"].items() if m["status"] == "accepted"),
                 key=lambda i: p["moments"]["items"][i]["start"])
    assert len(ids) == 2 and set(p["clips"]["items"]) == set(ids)
    times = {i: (p["moments"]["items"][i]["start"], p["moments"]["items"][i]["end"]) for i in ids}

    # Adjust: 2 clips, each with captions cut from the transcript
    page.click("#nextBtn")
    page.wait_for_selector("#clipsBar:not(.hidden)")
    assert page.locator("#clipChips .clip-chip").count() == 2
    p = project(page, sid)
    for cid, look in looks(p).items():
        a, b = times[cid]
        words = look["captions"]["words"]
        assert words and look["captions"]["fromTranscript"]
        assert all(w["text"].startswith("w") and w["end"] > a and w["start"] < b for w in words)
        assert look["captions"]["chunks"]

    # the AI hook as a text: every clip gets its own hook line
    by_id = {m["id"]: m for m in doc["moments"]}
    page.check("#clipHook")
    saved(page, sid, "p.clips.hook === true")
    for cid, look in looks(project(page, sid)).items():
        hooks = [t for t in look["texts"] if t.get("role") == "hook"]
        assert len(hooks) == 1 and hooks[0]["text"] == (by_id[cid]["hook"] or by_id[cid]["title"])

    # open clip 2, change it (remove the audio), Apply to all clips
    page.click("#clipChips .clip-chip >> nth=1")
    saved(page, sid, f"p.clips.active === '{ids[1]}'")
    assert project(page, sid)["start"] == times[ids[1]][0]
    page.check("#mute")
    saved(page, sid, "p.mute === true")
    page.click("#applyAll")
    saved(page, sid, "Object.values(p.clips.items).every((c) => c.look.mute === true || c === p.clips.items[p.clips.active])")
    p = project(page, sid)
    for cid, look in looks(p).items():
        assert look["mute"] is True
        hooks = [t for t in look["texts"] if t.get("role") == "hook"]
        assert hooks[0]["text"] == (by_id[cid]["hook"] or by_id[cid]["title"])      # own text kept
        assert all(times[cid][0] - 1 < w["start"] < times[cid][1] for w in look["captions"]["words"])  # own words kept

    page.screenshot(path=str(Path(tempfile.gettempdir()) / "clips_adjust.png"))

    # Export all accepted (Adjust -> Publish -> Export)
    page.click("#nextBtn")
    page.click("#nextBtn")
    page.wait_for_selector("#batchCard:not(.hidden)")
    assert "(2)" in page.text_content("#exportAllBtn")
    with page.expect_request("**/api/exports/batch") as req:
        page.click("#exportAllBtn")
    body = json.loads(req.value.post_data)
    assert [c["clip_id"] for c in body["clips"]] == ids
    for c in body["clips"]:
        s, (a, b) = c["spec"], times[c["clip_id"]]
        assert (s["start"], s["end"]) == (a, b) and s["mute"] is True
        cap_words = [w["text"] for ch in s["captions"]["chunks"] for line in ch["lines"] for w in line]
        assert cap_words and all(w.lower().startswith("w") for w in cap_words)   # from transcript.json (Bold Pop = UPPER)
        want = by_id[c["clip_id"]]["hook"] or by_id[c["clip_id"]]["title"]     # this clip's own hook text
        assert [" ".join(t["lines"]).split() for t in s["texts"]] == [want.upper().split()]
    page.wait_for_selector("#zipBtn:not(.hidden)", timeout=300000)
    rows = page.locator("#batchList .batch-item")
    assert rows.count() == 2
    assert page.locator("#batchList .batch-item a:not(.hidden)").count() == 2
    names = [rows.nth(i).locator(".name").text_content() for i in range(2)]
    assert names[0].startswith("01_") and names[1].startswith("02_") and all(n.endswith(".mp4") for n in names)
    zurl = page.get_attribute("#zipBtn", "href")
    z = zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(url + zurl).read()))
    assert [n for n in z.namelist() if n.endswith('.mp4')] == [n[:-4] + '/video.mp4' for n in names]   # a folder per clip
    page.screenshot(path=str(Path(tempfile.gettempdir()) / "clips_export.png"), full_page=True)

    # Export only the open clip -> its video in the Result
    active = project(page, sid)["clips"]["active"]
    page.click("#exportBtn")
    page.wait_for_selector("#resultBox:not(.hidden)", timeout=300000)
    first_url = page.get_attribute("#outVideo", "src")
    assert first_url and page.get_attribute("#dlBtn", "href") == first_url

    # back to Publish, open the other clip, then Export again: the old video must NOT be shown
    other = next(i for i in ids if i != active)
    page.click("#backBtn")
    page.click(f".pk-clip[data-clip='{other}']")
    saved(page, sid, f"p.clips.active === '{other}'")
    page.click("#nextBtn")
    page.wait_for_selector("#resultBox.hidden", state="attached")
    assert not page.get_attribute("#outVideo", "src")
    assert "settings changed" in page.text_content("#resultEmpty").lower()
    assert page.locator("#exportsList .export-item").count() == 1          # the earlier export is still listed
    assert page.locator("#exportsList .export-item.cur").count() == 0
    assert page.is_hidden("#batchStale")                                     # all clips are unchanged

    # back to the first clip: its export matches again and is shown
    page.click("#backBtn")
    page.click(f".pk-clip[data-clip='{active}']")
    saved(page, sid, f"p.clips.active === '{active}'")
    page.click("#nextBtn")
    page.wait_for_selector("#resultBox:not(.hidden)")
    assert page.get_attribute("#outVideo", "src") == first_url
    assert not errors, errors
