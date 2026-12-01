"""
Auto Clips in a real browser (Playwright + Chromium) on the 6-minute test video:
Find best moments -> cards + hype graph, ▶ Play stops at the end, accept / reject, filters,
keyboard (J / K / A / R / U / Space) and that the decisions reach the server.

Skipped when Playwright or its Chromium is not installed (see tests/test_browser.py).
"""

from __future__ import annotations

import json
import urllib.request

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

from moments_fixture import BURSTS, make  # noqa: E402
from test_browser import browser, server  # noqa: E402,F401  (fixtures: the app server + Chromium)


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    return make(tmp_path_factory.mktemp("moments_browser"))["path"]


def cards(page) -> list[dict]:
    return page.evaluate("""() => [...document.querySelectorAll('#amCards .am-card')].map((c) => ({
        id: c.dataset.id, active: c.classList.contains('active'),
        status: c.classList.contains('accepted') ? 'accepted' : c.classList.contains('rejected') ? 'rejected' : 'pending',
        range: c.querySelector('.am-range').textContent }))""")


def active(page):
    return next((c for c in cards(page) if c["active"]), None)


def server_statuses(server_url: str, sid: str) -> dict:
    with urllib.request.urlopen(f"{server_url}/api/sources/{sid}/moments") as r:
        return {m["id"]: m["status"] for m in json.load(r)["moments"]}


def test_auto_clips_in_the_browser(server, browser, video):  # noqa: F811
    page = browser.new_page(viewport={"width": 1400, "height": 1000})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(server)
    page.set_input_files("#fileInput", str(video))
    page.wait_for_function("document.body.innerText.includes('Uploaded —')", timeout=60000)
    page.click("#nextBtn")                                   # -> Moments
    page.wait_for_selector("#autoCard:not(.hidden)")

    # settings: Fast mode, 10 clips, 50-60 s
    page.click("#amFind")
    page.wait_for_selector("#amSettings:not(.hidden)")
    page.click("#amMode label:has-text('Fast')")
    page.click("#amCount label:has-text('10')")
    page.click("#amRun")
    page.wait_for_selector("#amCards .am-card", timeout=120000)
    found = cards(page)
    assert len(found) >= 3
    sid = page.evaluate("JSON.parse(localStorage.getItem('vc:recent'))[0].id")

    # the hype graph is visible and drawn
    page.wait_for_selector("#hypeGraph:not(.hidden)")
    ink = page.evaluate("""() => { const c = document.querySelector('#hypeGraph');
        const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let n = 0;
        for (let i = 3; i < d.length; i += 4) if (d[i] > 0) n++; return n / (d.length / 4); }""")
    assert ink > 0.05

    # every burst is in a card
    ranges = page.evaluate("""() => [...document.querySelectorAll('#amCards .am-card')].map((c) => c.dataset.id)""")
    assert len(ranges) == len(found)
    times = page.evaluate("""async (sid) => (await (await fetch(`/api/sources/${sid}/moments`)).json()).moments
        .map((m) => [m.start, m.end])""", sid)
    assert all(any(a <= b <= e for a, e in times) for b in BURSTS)

    # ▶ Play plays exactly the moment and stops at its end
    first = found[0]["id"]
    m0 = page.evaluate("""async ([sid, id]) => (await (await fetch(`/api/sources/${sid}/moments`)).json()).moments
        .find((m) => m.id === id)""", [sid, first])
    page.click(f'.am-card[data-id="{first}"] [data-act="play"]')
    page.wait_for_function("!document.querySelector('#srcVideo').paused")
    t0 = page.evaluate("document.querySelector('#srcVideo').currentTime")
    assert abs(t0 - m0["start"]) < 1.0
    page.evaluate(f"document.querySelector('#srcVideo').currentTime = {m0['end'] - 1.2}")   # skip to near the end
    page.wait_for_function("document.querySelector('#srcVideo').paused", timeout=10000)
    t1 = page.evaluate("document.querySelector('#srcVideo').currentTime")
    assert abs(t1 - m0["end"]) < 0.3, (t1, m0["end"])

    # accept the first (button), reject the second (click the card, then R)
    page.click(f'.am-card[data-id="{first}"] [data-act="accept"]')
    second = found[1]["id"]
    page.click(f'.am-card[data-id="{second}"] .am-title')
    assert active(page)["id"] == second
    page.keyboard.press("r")
    st = {c["id"]: c["status"] for c in cards(page)}
    assert st[first] == "accepted" and st[second] == "rejected"
    # the accepted moment is now the clip for Adjust / Export
    # (autosave runs 0.4 s after a change)
    page.wait_for_function("""([a, b]) => { const r = JSON.parse(localStorage.getItem('vc:project:'
        + JSON.parse(localStorage.getItem('vc:recent'))[0].id)); return r && Math.abs(r.project.start - a) < 0.01
        && Math.abs(r.project.end - b) < 0.01 && r.project.moments.items; }""", arg=[m0["start"], m0["end"]], timeout=3000)

    # filters
    for label, want in (("Accepted", 1), ("Rejected", 1), ("Pending", len(found) - 2), ("All", len(found))):
        page.click(f"#amFilter label:has-text('{label}')")
        assert len(cards(page)) == want, label

    # keyboard: K = next, J = previous, A = accept, U = undo, Space = play / pause
    page.click(f'.am-card[data-id="{found[2]["id"]}"] .am-title')
    page.keyboard.press("k")
    nxt = active(page)["id"]
    page.keyboard.press("j")
    assert active(page)["id"] == found[2]["id"] and nxt != found[2]["id"]
    page.keyboard.press("a")
    assert {c["id"]: c["status"] for c in cards(page)}[found[2]["id"]] == "accepted"
    page.keyboard.press("u")
    assert {c["id"]: c["status"] for c in cards(page)}[found[2]["id"]] == "pending"
    page.click(f'.am-card[data-id="{found[2]["id"]}"] .am-title')
    page.keyboard.press(" ")
    page.wait_for_function("!document.querySelector('#srcVideo').paused")
    page.keyboard.press(" ")
    page.wait_for_function("document.querySelector('#srcVideo').paused")
    # keys are ignored while typing in a box
    page.focus("#nStart")
    page.keyboard.press("a")
    assert {c["id"]: c["status"] for c in cards(page)}[found[2]["id"]] == "pending"

    # the decisions (and the undo) reached the server
    page.wait_for_timeout(800)
    saved = server_statuses(server, sid)
    assert saved[first] == "accepted" and saved[second] == "rejected" and saved[found[2]["id"]] == "pending"
    assert not errors, errors
    page.close()
