"""
The Framing tab in a real browser (Playwright + Chromium): smart start, corner handles, move, mouse
wheel, drawing a new box, the preview, our own source controls and the Space key.

Skipped when Playwright (or its Chromium) is not installed:
    venv\\Scripts\\python.exe -m pip install -r requirements-dev.txt
    venv\\Scripts\\python.exe -m playwright install chromium

The app runs in its own server process (free port, temporary storage folder).
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

from conftest import ROOT  # noqa: E402
from webcam_fixture import CAM_BOX, RED_PART, astro_cam_video, iou  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server():
    port, storage = free_port(), tempfile.mkdtemp(prefix="clipper_browser_")
    env = {**os.environ, "CLIPPER_STORAGE": storage}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
                            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
    yield url
    proc.kill()
    proc.wait()


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:   # Playwright installed but not its browser
            pytest.skip(f"Chromium for Playwright is not installed ({e.__class__.__name__})")
        yield b
        b.close()


@pytest.fixture(scope="module")
def video(tmp_path_factory) -> Path:
    return astro_cam_video(tmp_path_factory.mktemp("browser") / "stream.mp4")


# ------------------------------------------------------------------ helpers (all in page pixels)

def box_of(page, name: str) -> dict:
    """A slot box as fractions of the source picture (from its element's position)."""
    return page.evaluate("""(name) => {
      const ov = document.querySelector('#srcOv').getBoundingClientRect();
      const b = document.querySelector(`.lbox[data-id="r:${name}"]`).getBoundingClientRect();
      return {x: (b.left - ov.left) / ov.width, y: (b.top - ov.top) / ov.height,
              w: b.width / ov.width, h: b.height / ov.height};
    }""", name)


def ov_rect(page) -> dict:
    return page.evaluate("(() => { const r = document.querySelector('#srcOv').getBoundingClientRect();"
                         " return {x: r.left, y: r.top, w: r.width, h: r.height}; })()")


def handle_center(page, name: str, corner: str) -> tuple[float, float]:
    h = page.locator(f'.lbox[data-id="r:{name}"] .rs.{corner}')
    h.scroll_into_view_if_needed()          # the page may have scrolled (a taller options panel)
    r = h.bounding_box()
    return r["x"] + r["width"] / 2, r["y"] + r["height"] / 2


def drag(page, a: tuple[float, float], b: tuple[float, float]) -> None:
    page.mouse.move(*a)
    page.mouse.down()
    page.mouse.move((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, steps=4)
    page.mouse.move(*b, steps=4)
    page.mouse.up()
    settle(page)


def settle(page) -> None:
    """Wait 2 animation frames: the boxes are redrawn from the project in the animation loop."""
    page.evaluate("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))")


def preview_red(page, top: bool) -> float:
    """Fraction of red pixels in the preview's facecam band (top) or the rest (bottom)."""
    return page.evaluate("""(top) => {
      const cv = document.querySelector('#pv'), ctx = cv.getContext('2d');
      const split = +document.querySelector('#loSplitV').textContent.replace('%', '') / 100;
      const cut = Math.round(cv.height * split);
      const y0 = top ? 0 : cut + 4, y1 = top ? cut - 4 : cv.height;
      const d = ctx.getImageData(0, y0, cv.width, y1 - y0).data;
      let n = 0;
      for (let i = 0; i < d.length; i += 4) if (d[i] > 180 && d[i + 1] < 70 && d[i + 2] < 70) n++;
      return n / (d.length / 4);
    }""", top)


# ------------------------------------------------------------------ the test

def test_framing_in_the_browser(server, browser, video):
    page = browser.new_page(viewport={"width": 1600, "height": 1000})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(server)

    # upload, then to the Adjust step
    page.set_input_files("#fileInput", str(video))
    page.wait_for_function("document.body.innerText.includes('Uploaded —')", timeout=60000)
    page.click("#nextBtn")
    page.click("#nextBtn")
    page.wait_for_selector("#layGrid .lay-card")

    # our own controls below the picture (no native ones), and Space doesn't play while typing
    assert page.evaluate("!document.querySelector('#srcVideo').controls")
    page.fill(".ov-search", "a b")
    page.keyboard.press("Space")
    assert page.evaluate("document.querySelector('#srcVideo').paused")
    page.click("#srcPlay")
    page.wait_for_function("!document.querySelector('#srcVideo').paused")
    page.click("#srcPlay")
    page.evaluate("document.activeElement.blur()")

    # 1. smart start: picking the layout puts the FACECAM box on the webcam (detection may still run)
    page.locator("#layGrid .lay-card", has_text="Facecam + game").click()
    page.wait_for_selector('.lbox[data-id="r:facecam"]')
    page.wait_for_function("""(t) => {
      const ov = document.querySelector('#srcOv').getBoundingClientRect();
      const b = document.querySelector('.lbox[data-id="r:facecam"]').getBoundingClientRect();
      const x = (b.left - ov.left) / ov.width, y = (b.top - ov.top) / ov.height, w = b.width / ov.width, h = b.height / ov.height;
      const ix = Math.max(0, Math.min(x + w, t.x + t.w) - Math.max(x, t.x)), iy = Math.max(0, Math.min(y + h, t.y + t.h) - Math.max(y, t.y));
      return ix * iy / (w * h + t.w * t.h - ix * iy) > 0.5;
    }""", arg=CAM_BOX, timeout=60000)
    assert iou(box_of(page, "facecam"), CAM_BOX) > 0.5
    assert page.is_checked("#loFit")                                  # Fit band to webcam: on
    assert 0.3 < preview_red(page, top=True)                          # the webcam fills the top band
    assert preview_red(page, top=False) < 0.05

    # select the FACECAM slot (its row in the right panel)
    page.locator(".slot-row", has_text="FACECAM").click()
    assert "bigger" in page.locator(".slot-row", has_text="FACECAM").inner_text()

    # 2. every corner handle: dragging it inward moves that corner only; the opposite one stays put
    ov = ov_rect(page)
    for corner, sx, sy in [("se", -1, -1), ("nw", 1, 1), ("ne", -1, 1), ("sw", 1, -1)]:
        before = box_of(page, "facecam")
        x, y = handle_center(page, "facecam", corner)
        drag(page, (x, y), (x + 12 * sx, y + 8 * sy))
        after = box_of(page, "facecam")
        ex, ey = 1 / ov["w"] * 2, 1 / ov["h"] * 2                   # 2 px tolerance
        if "e" in corner:
            assert abs(after["x"] - before["x"]) < ex and after["w"] < before["w"], corner
        else:
            assert abs(after["x"] + after["w"] - before["x"] - before["w"]) < ex and after["w"] < before["w"], corner
        if "s" in corner:
            assert abs(after["y"] - before["y"]) < ey and after["h"] < before["h"], corner
        else:
            assert abs(after["y"] + after["h"] - before["y"] - before["h"]) < ey and after["h"] < before["h"], corner

    # 3. drag inside the (selected) box to move it
    ov = ov_rect(page)                      # (the page may have scrolled)
    before = box_of(page, "facecam")
    cx, cy = ov["x"] + (before["x"] + before["w"] / 2) * ov["w"], ov["y"] + (before["y"] + before["h"] / 2) * ov["h"]
    drag(page, (cx, cy), (cx + 40, cy + 15))
    after = box_of(page, "facecam")
    assert after["x"] * ov["w"] == pytest.approx(before["x"] * ov["w"] + 40, abs=2)
    assert after["y"] * ov["h"] == pytest.approx(before["y"] * ov["h"] + 15, abs=2)
    assert after["w"] == pytest.approx(before["w"], abs=1e-3)

    # 4. mouse wheel: smaller around the centre
    ov = ov_rect(page)                      # (the page may have scrolled)
    before = box_of(page, "facecam")
    cx, cy = ov["x"] + (before["x"] + before["w"] / 2) * ov["w"], ov["y"] + (before["y"] + before["h"] / 2) * ov["h"]
    page.mouse.move(cx, cy)
    page.mouse.wheel(0, 120)
    settle(page)
    after = box_of(page, "facecam")
    assert after["w"] < before["w"] * 0.97
    assert after["x"] + after["w"] / 2 == pytest.approx(before["x"] + before["w"] / 2, abs=0.003)

    # 5. draw a new box on an empty part of the source: over the red part of the webcam
    ov = ov_rect(page)                      # (the page may have scrolled)
    x, y, w, h = RED_PART
    page.mouse.move(1, 1)
    a = (ov["x"] + (x + 4) / 1920 * ov["w"], ov["y"] + (y + 4) / 1080 * ov["h"])
    b = (ov["x"] + (x + w - 4) / 1920 * ov["w"], ov["y"] + (y + h - 4) / 1080 * ov["h"])
    drag(page, a, b)
    drawn = box_of(page, "facecam")
    want = {"x": (x + 4) / 1920, "y": (y + 4) / 1080, "w": (w - 8) / 1920, "h": (h - 8) / 1080}
    assert iou(drawn, want) > 0.8, drawn

    # 6. the preview's top band is now the red part of the webcam (Fit: the band takes its shape)
    page.wait_for_timeout(200)
    assert preview_red(page, top=True) > 0.9
    # (the game band is not checked here: with the facecam band at 60 % the centred GAME box is wide
    #  enough to reach the red left side of the test picture and the webcam – the overlap warning's job)

    # moving the split by hand turns Fit off
    page.locator("#loSplit").fill("45")
    assert not page.is_checked("#loFit")

    # the same tools on the other layouts: the FACECAM box is kept, 4 corner handles everywhere
    for card, slot, row in [("Big facecam", "facecam", "FACECAM"), ("Facecam bubble", "facecam", "FACECAM"),
                            ("Three bands", "band1", "BAND 1")]:
        cam = box_of(page, "facecam")                                     # the box just before switching
        page.locator("#layGrid .lay-card", has_text=card).click()
        page.wait_for_selector(f'.lbox[data-id="r:{slot}"]')
        settle(page)
        assert page.locator(f'.lbox[data-id="r:{slot}"] .rs').count() == 4, card
        if slot == "facecam":
            assert iou(box_of(page, "facecam"), cam) > 0.95, card       # free shape: not re-shaped
        page.locator(".slot-row", has_text=row).click()
        before = box_of(page, slot)
        x, y = handle_center(page, slot, "se")
        d = -15 if before["w"] > 0.5 else 15                               # big box: smaller, small box: bigger
        drag(page, (x, y), (x + d, y + d))
        assert (box_of(page, slot)["w"] - before["w"]) * d > 0, card
    page.locator("#layGrid .lay-card", has_text="Big facecam").click()
    assert page.is_visible("#loFit")                                      # Fit is there too

    assert not errors, errors
    page.close()
