"""
Publish Kit in a real browser (Playwright + Chromium), with a FAKE AI provider (no real API calls).

The app runs in a thread of THIS process (not a subprocess), so the test can put the fake provider
in app.moments.llm.override. Flow: Smart mode with a cached transcript -> accept 2 moments ->
Adjust → Text: suggest hooks, pick one (top on "Full-screen game", on the band line on
"Facecam + game"), Apply hook style to all -> Publish: generate the kit, pick a title, copy it,
edit the description (locks it), the YouTube / Instagram / TikTok / Facebook tabs.
"""

from __future__ import annotations

import json
import threading
import time

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

import uvicorn  # noqa: E402

from app import main  # noqa: E402
from app.moments import llm  # noqa: E402
from moments_fixture import make  # noqa: E402
from test_browser import browser, free_port  # noqa: E402,F401  (fixture: Chromium)
from test_publish import GOOD, FakeLLM, write_transcript  # noqa: E402


@pytest.fixture(scope="module")
def server():
    port = free_port()
    srv = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.1)
    old = llm.override
    llm.override = FakeLLM(field_answers={"hooks": ["Fresh hook one", "Fresh hook two", "Fresh hook three",
                                                    "Fresh hook four", "Fresh hook five"]})
    yield f"http://127.0.0.1:{port}"
    llm.override = old
    srv.should_exit = True
    th.join(5)


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    return make(tmp_path_factory.mktemp("publish_browser"))["path"]


def project(page, sid):
    return page.evaluate("(sid) => JSON.parse(localStorage.getItem(`vc:project:${sid}`)).project", sid)


def saved(page, sid, cond: str):
    page.wait_for_function(f"(() => {{ const r = JSON.parse(localStorage.getItem('vc:project:{sid}'));"
                           f" const p = r && r.project; return !!p && ({cond}); }})()", timeout=15000)


def hook_of(p):
    return next(t for t in p["texts"] if t.get("role") == "hook")


def band_line(page) -> float:
    """y of the line between the facecam and the game band, as a fraction of the output height."""
    return page.evaluate("""async () => {
        const L = await import(document.querySelector('script[type=module]').src.replace('main.js', 'layouts.js'));
        const p = JSON.parse(localStorage.getItem(`vc:project:${JSON.parse(localStorage.getItem('vc:recent'))[0].id}`)).project;
        const W = 1080, H = 1920, r = L.slotRects(p.layout, W, H).filter((x) => !x.pip);
        const cam = r.find((x) => x.kind === 'facecam'), game = r.find((x) => x.kind === 'game');
        return (cam.y + cam.h === game.y ? game.y : cam.y) / H; }""")


def test_publish_kit_in_the_browser(server, browser, video):  # noqa: F811
    ctx = browser.new_context(viewport={"width": 1500, "height": 1000})
    ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=server)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(server)
    page.set_input_files("#fileInput", str(video))
    page.wait_for_function("document.body.innerText.includes('Uploaded —')", timeout=60000)
    sid = page.evaluate("JSON.parse(localStorage.getItem('vc:recent'))[0].id")
    write_transcript(main.sources.folder(sid))

    # Moments: Smart (the transcript is cached), accept 2
    page.click("#nextBtn")
    page.click("#amFind")
    page.click("#amMode label:has-text('Smart')")
    page.click("#amCount label:has-text('5')")
    page.click("#amRun")
    page.wait_for_selector("#amCards .am-card", timeout=120000)
    page.click("#amCards .am-card >> nth=0")
    page.keyboard.press("a")
    page.keyboard.press("a")
    saved(page, sid, "Object.keys(p.clips?.items || {}).length === 2")
    p = project(page, sid)
    ids = sorted(p["clips"]["items"], key=lambda i: p["moments"]["items"][i]["start"])

    # Adjust → Text: suggest hooks (fake AI), pick the 2nd
    page.click("#nextBtn")
    page.click("#clipChips .clip-chip >> nth=0")
    saved(page, sid, f"p.clips.active === '{ids[0]}'")
    page.click(".tab[data-tab=text]")
    page.wait_for_selector("#hookBox:not(.hidden)")
    page.click("#hookSuggest")
    page.wait_for_function("document.querySelectorAll('#hookChips .hook-chip').length === 5", timeout=30000)
    assert page.locator("#hookChips .hook-chip").all_text_contents() == GOOD["hooks"]
    page.click(f"#hookChips .hook-chip >> nth=1")
    saved(page, sid, f"p.texts.some((t) => t.role === 'hook' && t.text === {json.dumps(GOOD['hooks'][1])})")
    p = project(page, sid)
    h, (a, b) = hook_of(p), (p["start"], p["end"])
    assert h["anim_in"] == "pop" and h["outline_width"] >= 6 and h["hookSecs"] == 3
    assert h["from"] == a and h["to"] == pytest.approx(a + 3)            # the first 3 s
    assert h["y"] < 0.12                                                   # Full-screen game: at the top

    # Facecam + game: the hook sits on the line between the bands
    page.click(".tab[data-tab=framing]")
    page.click("#layGrid .lay-card:has-text('Facecam + game')")
    saved(page, sid, "p.layout.id === 'facecam_game'")
    page.click(".tab[data-tab=text]")
    page.click(f"#hookChips .hook-chip >> nth=2")
    saved(page, sid, f"p.texts.some((t) => t.role === 'hook' && t.text === {json.dumps(GOOD['hooks'][2])})")
    p = project(page, sid)
    h = hook_of(p)
    centre = page.evaluate("""async (sid) => {
        const T = await import(document.querySelector('script[type=module]').src.replace('main.js', 'text.js'));
        const p = JSON.parse(localStorage.getItem(`vc:project:${sid}`)).project;
        const t = p.texts.find((x) => x.role === 'hook'), b = T.textBox(t, 1080, 1920);
        return b.y + b.h / 2; }""", sid)
    assert abs(centre - band_line(page)) < 0.01, (centre, band_line(page))
    # Whole clip
    page.click("#hookTime label:has-text('Whole clip')")
    saved(page, sid, "p.texts.find((t) => t.role === 'hook').from === null")

    # Apply hook style to all: clip 2 gets the same style / place / timing, with ITS own text
    page.click("#hookAll")
    saved(page, sid, f"(p.clips.items['{ids[1]}'].look.texts || []).some((t) => t.role === 'hook')")
    p = project(page, sid)
    h1, h2 = hook_of(p), hook_of(p["clips"]["items"][ids[1]]["look"])
    assert h2["y"] == h1["y"] and h2["size"] == h1["size"] and h2["from"] is None
    assert h2["text"] != h1["text"]
    doc = page.evaluate("async (sid) => (await (await fetch(`/api/sources/${sid}/moments`)).json())", sid)
    m2 = next(m for m in doc["moments"] if m["id"] == ids[1])
    assert h2["text"] == (m2["hook"] or m2["title"])

    # Publish: the kit of clip 1 (already made by "Suggest hooks")
    page.click("#nextBtn")
    page.wait_for_selector("#pkFields .pk-field[data-f=title] .chip")
    assert page.locator("#pkClips .pk-clip").count() == 2
    assert "basic" not in (page.text_content("#pkBadge") or "")
    title = page.locator("#pkFields .pk-field[data-f=title]")
    title.locator(".chip >> nth=2").click()
    page.wait_for_function(f"document.querySelector('#pkFields .pk-field[data-f=title] .pk-val').value === {json.dumps(GOOD['titles'][2])}")
    assert title.locator(".pk-lock").get_attribute("aria-pressed") == "true"   # picked -> locked
    count = title.locator(".pk-count").text_content()
    assert count.startswith(f"{len(GOOD['titles'][2])}/100")
    # copy button
    title.locator(".pk-copy").click()
    page.wait_for_function(f"document.body.dataset.copied === {json.dumps(GOOD['titles'][2])}")
    assert page.evaluate("navigator.clipboard.readText()") == GOOD["titles"][2]
    # edit the description by hand -> saved and locked; the counter turns red when too long
    desc = page.locator("#pkFields .pk-field[data-f=description]")
    desc.locator(".pk-val").fill("My own description 🔥 " + "x" * 600)
    page.wait_for_function("document.querySelector('#pkFields .pk-field[data-f=description] .pk-count').classList.contains('bad')")
    desc.locator(".pk-val").fill("My own description 🔥 with a strong first line.\nMore context here.")
    page.wait_for_function("document.querySelector('#pkFields .pk-field[data-f=description] .pk-lock').getAttribute('aria-pressed') === 'true'",
                           timeout=10000)
    kit = page.evaluate(f"async () => (await (await fetch('/api/clips/{ids[0]}/publish-kit')).json())")
    assert kit["fields"]["description"]["value"].startswith("My own description 🔥") and kit["fields"]["description"]["locked"]

    # per-platform tabs show the final text
    page.wait_for_function(f"document.querySelector('#pkPlat').innerText.includes({json.dumps(GOOD['titles'][2])})")
    yt = page.text_content("#pkPlat")
    assert "#shorts" in yt and "My own description" in yt
    for plat in ("instagram", "tiktok", "facebook"):
        page.click(f"#pkPlatTabs [data-plat={plat}]")
        page.wait_for_function(f"document.querySelector('#pkPlatTabs [data-plat={plat}]').getAttribute('aria-selected') === 'true'")
        caption = page.locator("#pkPlat .pk-pre").text_content()
        assert caption == kit["platforms"][plat]["caption"] or caption.startswith("My own description")
        assert sum(w.startswith("#") for w in caption.split()) <= 5
    page.click("#pkPlatTabs [data-plat=instagram]")
    page.click("#pkPlat [data-copy=all]")
    page.wait_for_function("document.body.dataset.copied.startsWith('My own description')")

    # Generate for all: clip 2 gets its kit too
    page.click("#pkAllBtn")
    page.wait_for_function("[...document.querySelectorAll('#pkClips .pk-st')].every((s) => s.textContent.includes('AI'))",
                           timeout=30000)
    # thumbnail: find the best frames, edit, export
    page.click("#thFind")
    page.wait_for_selector("#thCands .th-cand[data-t]", timeout=60000)
    page.wait_for_selector("#thEditor:not(.hidden)")
    saved(page, sid, f"!!(p.thumbs && p.thumbs['{ids[0]}'])")
    p = project(page, sid)
    d = p["thumbs"][ids[0]]
    first_t = float(page.get_attribute("#thCands .th-cand[data-t] >> nth=0", "data-t"))
    assert d["t"] == first_t and d["text"]["value"] == GOOD["thumbnail_texts"][0]    # best frame + the kit's text
    page.click("#thProps [data-act=color][data-color=red]")
    page.click("#thProps [data-act=sticker][data-ref='1f525']")
    page.fill("#thProps [data-k=zoom]", "1.5")
    page.dispatch_event("#thProps [data-k=zoom]", "input")
    saved(page, sid, f"p.thumbs['{ids[0]}'].stickers.length === 1 && p.thumbs['{ids[0]}'].text.color === 'red'"
                     f" && p.thumbs['{ids[0]}'].view['1080x1920'].zoom === 1.5")
    ink = page.evaluate("""() => { const c = document.querySelector('#thCanvas'), d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
        let red = 0; for (let i = 0; i < d.length; i += 4) if (d[i] > 220 && d[i + 1] < 90 && d[i + 2] < 90) red++; return red; }""")
    assert ink > 200, ink                                                              # the red text is drawn
    page.click("#thRender")
    page.wait_for_function("document.querySelectorAll('#thFiles .th-file').length === 2", timeout=120000)
    imgs = page.evaluate("""async () => Promise.all([...document.querySelectorAll('#thFiles a[download$=".jpg"]')].map(async (a) => {
        const b = await (await fetch(a.href)).blob(); const im = await createImageBitmap(b); return [im.width, im.height, b.size]; }))""")
    assert sorted(i[:2] for i in imgs) == [[1080, 1920], [1280, 720]] and all(i[2] <= 2 * 1024 * 1024 for i in imgs)
    # the Export step offers the cover (off by default)
    page.click("#nextBtn")
    page.wait_for_selector("#coverRow:not(.hidden)")
    assert not page.is_checked("#coverOn")
    page.click("#backBtn")

    page.screenshot(path=str(__import__("tempfile").gettempdir() + "/publish_step.png"), full_page=True)

    # phone width: nothing wider than the screen (no sideways scrolling)
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_timeout(300)
    page.screenshot(path=str(__import__("tempfile").gettempdir() + "/publish_phone.png"), full_page=True)
    wide = page.evaluate("""() => [...document.querySelectorAll('.view:not(.hidden) *')]
        .filter((e) => e.getBoundingClientRect().right > innerWidth + 1 && e.offsetParent && !e.closest('.th-cands'))   // the frame strip scrolls on purpose
        .slice(0, 5).map((e) => e.tagName + '#' + e.id + '.' + e.className)""")
    assert page.evaluate("document.documentElement.scrollWidth") <= 390 and not wide, wide
    assert not errors, errors


SAMPLES = ["👍🏽", "👨‍👩‍👧", "🇮🇳🇺🇸", "1️⃣", "क्षमा", "नमस्ते दोस्तों", "No way 😱🔥", "é", "Ünïcödé", "🏴󠁧󠁢󠁳󠁣󠁴󠁿 flag",
           "भाई क्या शॉट है 🔥", "किन्नर", "áb"]


def test_browser_and_server_count_characters_the_same(server, browser):  # noqa: F811
    from app.publish import textutil as tu
    page = browser.new_page()
    page.goto(server)
    seen = page.evaluate("""async (xs) => { const K = await import(document.querySelector('script[type=module]').src.replace('main.js', 'publish-kit.js')); return xs.map((s) => K.chars(s)); }""",
                         SAMPLES)
    assert seen == [tu.count(s) for s in SAMPLES], list(zip(SAMPLES, seen, [tu.count(s) for s in SAMPLES]))


def test_channel_profile_dialog(server, browser):  # noqa: F811
    page = browser.new_page()
    page.goto(server)
    page.click("#profileBtn")
    page.wait_for_selector("#profileDlg[open]")
    page.fill("#pfName", "ClipKing")
    page.select_option("#pfLang", "hinglish")
    page.fill("#pfCredit", "By {author}")                       # a wrong placeholder -> the 400 is shown
    page.click("#profileSave")
    page.wait_for_function("document.querySelector('#profileErr').textContent.includes('{author}')")
    assert page.is_visible("#profileDlg")
    page.fill("#pfCredit", "🎥 Credit: {streamer} – {source_link}")
    page.fill("#pfTags", "#ClipKing #gaming")
    page.fill("#pfBanned", "damn, insane")
    page.click("#profileSave")
    page.wait_for_function("!document.querySelector('#profileDlg').open")
    p = page.evaluate("async () => (await (await fetch('/api/profile')).json())")
    assert p["channel_name"] == "ClipKing" and p["language"] == "hinglish"
    assert p["always_hashtags"] == ["#ClipKing", "#gaming"] and p["banned_words"] == ["damn", "insane"]
    main.PROFILE_FILE.unlink(missing_ok=True)
