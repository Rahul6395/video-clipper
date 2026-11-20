"""
Make the starter overlay packs (original designs, drawn with Pillow) and the manifest
static/overlays/packs.json.

    python tools/make_overlays.py

- 49 transparent images in 8 packs, at 2x resolution (a 300 px wide sticker on a 1080 px video is
  600 px wide here), so they stay sharp.
- Everything is drawn here from simple shapes + the app's own OFL fonts. No game logos, no copied art.
- 3 are animated PNGs (APNG: REC blink, LIVE pulse, 3-2-1 countdown). APNG keeps soft transparency
  (GIF can't), browsers play it, and FFmpeg 5.1+ can decode it.
- thumbs/ has a small PNG of every item for the library panel.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "static" / "overlays"
FONTS = ROOT / "static" / "fonts" / "ttf"
SS = 4            # draw 4x bigger, then shrink -> smooth edges


def font(name: str, size: float) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONTS / f"{name}.ttf"), int(size))


class Canvas:
    """A transparent picture of w x h final pixels. All coordinates below are in final pixels."""

    def __init__(self, w: int, h: int):
        self.w, self.h = w, h
        self.im = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
        self.d = ImageDraw.Draw(self.im)

    def _s(self, *v):
        return [x * SS for x in v]

    def rrect(self, x, y, w, h, r, fill=None, outline=None, width=0):
        self.d.rounded_rectangle(self._s(x, y, x + w, y + h), radius=r * SS, fill=fill, outline=outline, width=int(width * SS))

    def ellipse(self, x, y, w, h, fill=None, outline=None, width=0):
        self.d.ellipse(self._s(x, y, x + w, y + h), fill=fill, outline=outline, width=int(width * SS))

    def poly(self, pts, fill=None, outline=None, width=0):
        p = [(a * SS, b * SS) for a, b in pts]
        self.d.polygon(p, fill=fill)
        if outline and width:
            self.d.line(p + [p[0]], fill=outline, width=int(width * SS), joint="curve")

    def line(self, pts, fill, width):
        self.d.line([(a * SS, b * SS) for a, b in pts], fill=fill, width=int(width * SS), joint="curve")

    def text(self, cx, cy, txt, name, size, fill, stroke=0, stroke_fill=None, anchor="mm"):
        self.d.text((cx * SS, cy * SS), txt, font=font(name, size * SS), fill=fill, anchor=anchor,
                    stroke_width=int(stroke * SS), stroke_fill=stroke_fill)

    def gradient(self, x, y, w, h, c1, c2, mask_fn, horizontal=False):
        """Paint a 2-colour gradient through a mask drawn by mask_fn(draw, scale)."""
        W, H = int(w * SS), int(h * SS)
        g = Image.linear_gradient("L").resize((W, H) if not horizontal else (H, W))
        if horizontal:
            g = g.rotate(90, expand=True).transpose(Image.FLIP_LEFT_RIGHT)
        grad = Image.composite(Image.new("RGBA", (W, H), c2), Image.new("RGBA", (W, H), c1), g)
        mask = Image.new("L", (W, H), 0)
        mask_fn(ImageDraw.Draw(mask), SS)
        self.im.paste(grad, (int(x * SS), int(y * SS)), mask)

    def glow(self, radius, color):
        """A soft glow behind everything drawn so far."""
        a = self.im.getchannel("A").filter(ImageFilter.GaussianBlur(radius * SS))
        g = Image.new("RGBA", self.im.size, color)
        g.putalpha(a)
        self.im = Image.alpha_composite(g, self.im)
        self.d = ImageDraw.Draw(self.im)

    def image(self) -> Image.Image:
        return self.im.resize((self.w, self.h), Image.LANCZOS)


# ------------------------------------------------------------------ shape helpers

def star_pts(cx, cy, ro, ri, n=5, rot=-90):
    pts = []
    for i in range(n * 2):
        r = ro if i % 2 == 0 else ri
        a = math.radians(rot + i * 180 / n)
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def burst_pts(cx, cy, ro, ri, n=14, jitter=0.0):
    pts = []
    for i in range(n * 2):
        r = ro * (1 - jitter * ((i * 7) % 3) / 3) if i % 2 == 0 else ri
        a = math.radians(-90 + i * 180 / n)
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


WHITE, BLACK = (255, 255, 255, 255), (0, 0, 0, 255)
GOLD, RED, CYAN = (255, 196, 0, 255), (235, 32, 52, 255), (0, 220, 255, 255)

# ------------------------------------------------------------------ the packs

def wanted(stars):
    c = Canvas(900, 200)
    c.rrect(4, 4, 892, 192, 40, fill=(0, 0, 0, 150))
    c.text(150, 100, "WANTED", "anton", 74, WHITE)
    for i in range(5):
        cx = 330 + i * 125
        filled = i < stars
        c.poly(star_pts(cx, 100, 58, 24), fill=GOLD if filled else (255, 255, 255, 40),
               outline=BLACK if filled else (255, 255, 255, 200), width=6)
    return c.image()


def live_badge(dot_alpha=255):
    c = Canvas(400, 160)
    c.rrect(4, 4, 392, 152, 30, fill=RED)
    c.ellipse(42, 52, 56, 56, fill=(255, 255, 255, dot_alpha))
    c.text(245, 82, "LIVE", "montserrat-900", 84, WHITE)
    return c.image()


def rec(dot=True):
    c = Canvas(360, 140)
    c.rrect(4, 4, 352, 132, 24, fill=(0, 0, 0, 140))
    if dot:
        c.ellipse(36, 34, 72, 72, fill=RED)
    c.text(232, 72, "REC", "montserrat-900", 76, WHITE)
    return c.image()


def play_triangle(c, x, cy, h, fill):
    """▶ drawn as a shape (the fonts have no ▶ glyph)."""
    c.poly([(x, cy - h / 2), (x + h * 0.87, cy), (x, cy + h / 2)], fill=fill)


def vhs_date():
    c = Canvas(720, 200)
    c.text(20, 60, "PLAY", "poppins-800", 64, WHITE, anchor="lm")
    play_triangle(c, 200, 58, 46, WHITE)
    c.text(20, 150, "JAN. 01 1999   12:00 AM", "poppins-800", 50, WHITE, anchor="lm")
    c.glow(6, (120, 200, 255, 200))
    return c.image()


def play_corner():
    c = Canvas(560, 220)
    c.text(30, 110, "PLAY", "poppins-800", 120, (60, 255, 120, 255), anchor="lm")
    play_triangle(c, 370, 106, 90, (60, 255, 120, 255))
    for y in range(20, 200, 10):                      # scan lines
        c.d.line([(0, y * SS), (560 * SS, y * SS)], fill=(0, 0, 0, 70), width=SS * 2)
    c.glow(8, (60, 255, 120, 160))
    return c.image()


def subscribe(done=False):
    c = Canvas(780, 200)
    c.rrect(4, 4, 772, 192, 96, fill=(110, 110, 110, 255) if done else RED)
    if done:
        c.text(360, 100, "SUBSCRIBED", "poppins-800", 70, WHITE)
        c.line([(640, 100), (665, 128), (712, 70)], WHITE, 14)          # ✓ drawn as a line
    else:
        c.rrect(60, 55, 120, 90, 24, fill=WHITE)
        c.poly([(103, 76), (103, 124), (143, 100)], fill=RED)
        c.text(470, 102, "SUBSCRIBE", "poppins-800", 78, WHITE)
    return c.image()


def round_icon(bg, draw_fn):
    c = Canvas(260, 260)
    c.ellipse(6, 6, 248, 248, fill=bg, outline=WHITE, width=8)
    draw_fn(c)
    return c.image()


def heart(c, cx=130, cy=138, s=1.0, fill=WHITE):
    r = 34 * s
    c.ellipse(cx - 2 * r + 4, cy - 1.6 * r, 2 * r, 2 * r, fill=fill)
    c.ellipse(cx - 4, cy - 1.6 * r, 2 * r, 2 * r, fill=fill)
    c.poly([(cx - 2 * r + 6, cy - 0.35 * r), (cx + 2 * r - 6, cy - 0.35 * r), (cx, cy + 1.7 * r)], fill=fill)


def bell(c):
    c.poly([(130, 58), (176, 92), (184, 160), (200, 176), (60, 176), (76, 160), (84, 92)], fill=WHITE)
    c.ellipse(112, 176, 36, 30, fill=WHITE)
    c.ellipse(121, 44, 18, 18, fill=WHITE)


def share(c):
    c.line([(80, 172), (80, 130), (110, 104), (170, 104)], WHITE, 22)
    c.poly([(160, 66), (206, 104), (160, 142)], fill=WHITE)


def follow():
    c = Canvas(640, 190)
    c.rrect(4, 4, 632, 182, 90, fill=(124, 77, 255, 255))
    c.text(320, 96, "+ FOLLOW", "poppins-800", 82, WHITE)
    return c.image()


def arrow(direction):
    c = Canvas(300, 300)
    pts = [(150, 20), (280, 150), (200, 150), (200, 280), (100, 280), (100, 150), (20, 150)]   # pointing up
    rot = {"up": 0, "right": 90, "down": 180, "left": 270}[direction]
    a = math.radians(rot)
    pts = [(150 + (x - 150) * math.cos(a) - (y - 150) * math.sin(a), 150 + (x - 150) * math.sin(a) + (y - 150) * math.cos(a)) for x, y in pts]
    c.poly(pts, fill=(255, 214, 0, 255), outline=BLACK, width=12)
    return c.image()


def circle_highlight():
    c = Canvas(520, 520)
    c.ellipse(20, 20, 480, 480, outline=RED, width=22)
    c.glow(8, (255, 60, 60, 150))
    return c.image()


def bubble(kind):
    c = Canvas(720, 460)
    if kind == "round":
        c.ellipse(20, 20, 680, 340, fill=WHITE, outline=BLACK, width=10)
        c.poly([(200, 320), (150, 440), (300, 340)], fill=WHITE)
        c.line([(200, 336), (150, 440), (300, 350)], BLACK, 10)
    elif kind == "think":
        c.ellipse(20, 20, 680, 330, fill=WHITE, outline=BLACK, width=10)
        c.ellipse(150, 350, 70, 50, fill=WHITE, outline=BLACK, width=8)
        c.ellipse(105, 410, 40, 30, fill=WHITE, outline=BLACK, width=6)
    else:   # shout
        c.poly(burst_pts(360, 210, 340, 220, n=16, jitter=0.25), fill=WHITE, outline=BLACK, width=10)
    return c.image()


def title_bar(style):
    c = Canvas(1000, 220)
    if style == "slash":
        c.gradient(0, 30, 1000, 160, (255, 61, 110, 255), (255, 184, 0, 255),
                   lambda d, k: d.polygon([(60 * k, 0), (1000 * k, 0), (940 * k, 160 * k), (0, 160 * k)], fill=255), horizontal=True)
    elif style == "neon":
        c.rrect(20, 30, 960, 160, 80, outline=CYAN, width=12)
        c.glow(12, (0, 220, 255, 200))
    else:   # ribbon
        c.poly([(0, 60), (90, 60), (60, 120), (90, 180), (0, 180)], fill=(150, 20, 30, 255))
        c.poly([(1000, 60), (910, 60), (940, 120), (910, 180), (1000, 180)], fill=(150, 20, 30, 255))
        c.rrect(70, 30, 860, 150, 10, fill=RED)
    return c.image()


def lower_third(style):
    c = Canvas(1000, 260)
    if style == "two_tone":
        c.rrect(0, 40, 840, 110, 8, fill=(15, 15, 20, 230))
        c.rrect(0, 150, 600, 70, 8, fill=(255, 61, 110, 255))
        c.rrect(0, 40, 18, 180, 4, fill=GOLD)
    elif style == "glass":
        c.rrect(10, 40, 900, 180, 36, fill=(255, 255, 255, 60), outline=(255, 255, 255, 200), width=4)
        c.rrect(40, 70, 12, 120, 6, fill=CYAN)
    else:   # angled
        c.gradient(0, 50, 900, 160, (40, 40, 60, 240), (90, 30, 160, 240),
                   lambda d, k: d.polygon([(0, 0), (900 * k, 0), (840 * k, 160 * k), (0, 160 * k)], fill=255), horizontal=True)
        c.poly([(840, 50), (900, 50), (840, 210), (780, 210)], fill=GOLD)
    return c.image()


def burst_word(word, c1, c2, txt_fill, size=(600, 480)):
    w, h = size
    c = Canvas(w, h)
    c.poly(burst_pts(w / 2, h / 2, min(w, h) * 0.48, min(w, h) * 0.32, n=12, jitter=0.2), fill=c1, outline=BLACK, width=10)
    c.poly(burst_pts(w / 2, h / 2, min(w, h) * 0.36, min(w, h) * 0.26, n=12), fill=c2)
    c.text(w / 2, h / 2, word, "bangers", min(w, h) * 0.3, txt_fill, stroke=8, stroke_fill=BLACK)
    return c.image()


def countdown_frame(n):
    c = Canvas(400, 400)
    c.ellipse(10, 10, 380, 380, fill=(0, 0, 0, 170), outline=WHITE, width=12)
    c.text(200, 205, n, "anton", 230 if len(n) == 1 else 150, WHITE)
    return c.image()


def word_badge(word, c1, c2, size=(560, 260), fnt="anton"):
    w, h = size
    c = Canvas(w, h)
    c.text(w / 2, h / 2, word, fnt, h * 0.72, c1, stroke=10, stroke_fill=BLACK)
    c.glow(10, c2)
    return c.image()


def mission(top, bottom, color):
    c = Canvas(1000, 280)
    c.rrect(10, 20, 980, 240, 16, fill=(10, 10, 14, 220), outline=color, width=8)
    c.text(500, 92, top, "anton", 74, color)
    c.text(500, 190, bottom, "anton", 110, WHITE)
    return c.image()


def level_up():
    c = Canvas(800, 280)
    c.text(400, 150, "LEVEL UP!", "bangers", 180, CYAN, stroke=10, stroke_fill=(0, 40, 80, 255))
    for x in (60, 740):
        c.poly([(x, 40), (x + 40, 100), (x - 40, 100)], fill=GOLD)
        c.poly([(x, 120), (x + 40, 180), (x - 40, 180)], fill=GOLD)
    c.glow(10, (0, 220, 255, 140))
    return c.image()


def checkpoint():
    c = Canvas(820, 220)
    c.rrect(10, 20, 800, 180, 90, fill=(30, 180, 90, 240))
    c.line([(90, 50), (90, 175)], WHITE, 12)
    c.poly([(96, 52), (170, 75), (96, 100)], fill=WHITE)
    c.text(480, 112, "CHECKPOINT", "montserrat-900", 84, WHITE)
    return c.image()


def border(style):
    W, H = 2160, 3840     # a 1080x1920 frame at 2x; stretched to fill any canvas
    c = Canvas(W, H)
    if style == "neon":
        c.rrect(40, 40, W - 80, H - 80, 80, outline=(255, 61, 230, 255), width=28)
        c.glow(18, (255, 61, 230, 220))
    elif style == "film":
        c.d.rectangle([0, 0, 150 * SS, H * SS], fill=(15, 15, 15, 255))
        c.d.rectangle([(W - 150) * SS, 0, W * SS, H * SS], fill=(15, 15, 15, 255))
        for y in range(40, H, 160):
            for x in (45, W - 105):
                c.rrect(x, y, 60, 90, 12, fill=(235, 235, 235, 255))
    else:   # comic panel
        c.d.rectangle([0, 0, W * SS - 1, H * SS - 1], outline=BLACK, width=70 * SS)
        c.d.rectangle([60 * SS, 60 * SS, (W - 60) * SS, (H - 60) * SS], outline=WHITE, width=24 * SS)
    return c.image()


# ------------------------------------------------------------------ manifest + saving

# pack: id, name, category, tier, items (id, name, tags, x, y, w, make, [extra])
def packs():
    return [
        ("wanted", "Wanted", "Action", "free",
         [(f"stars_{n}", f"Wanted {n} star{'s' if n != 1 else ''}", "wanted stars police heat level",
           0.05, 0.05, 0.6, (lambda n=n: wanted(n))) for n in range(6)]),
        ("on_air", "On Air", "Media", "free", [
            ("live", "LIVE badge", "live stream badge red", 0.04, 0.04, 0.28, live_badge),
            ("live_pulse", "LIVE badge (pulsing)", "live stream badge red animated", 0.04, 0.04, 0.28,
             ("anim", [live_badge(a) for a in (255, 200, 120, 60, 120, 200)], 160)),
            ("rec", "REC", "rec record recording camera", 0.04, 0.04, 0.26, rec),
            ("rec_blink", "REC (blinking)", "rec record recording camera animated blink", 0.04, 0.04, 0.26,
             ("anim", [rec(True), rec(False)], 600)),
            ("vhs_date", "VHS date stamp", "vhs retro tape date 90s", 0.04, 0.82, 0.55, vhs_date),
            ("play_corner", "Retro PLAY corner", "play retro vhs green", 0.04, 0.04, 0.42, play_corner),
        ]),
        ("social", "Social", "Social", "free", [
            ("subscribe", "SUBSCRIBE button", "subscribe youtube button red", 0.2, 0.8, 0.6, subscribe),
            ("subscribed", "SUBSCRIBED button", "subscribed done grey", 0.2, 0.8, 0.6, lambda: subscribe(True)),
            ("like", "Like (heart)", "like heart love", 0.42, 0.7, 0.18, lambda: round_icon((255, 61, 110, 255), heart)),
            ("bell", "Bell", "bell notification notify", 0.42, 0.7, 0.18, lambda: round_icon((255, 170, 0, 255), bell)),
            ("follow", "+ FOLLOW", "follow button purple", 0.25, 0.8, 0.5, follow),
            ("share", "Share", "share arrow send", 0.42, 0.7, 0.18, lambda: round_icon((46, 204, 113, 255), share)),
        ]),
        ("pointers", "Pointers", "Gaming", "free", [
            *[(f"arrow_{d}", f"Arrow {d}", f"arrow {d} point look", 0.4, 0.4, 0.2, (lambda d=d: arrow(d)))
              for d in ("up", "down", "left", "right")],
            ("circle", "Circle highlight", "circle highlight ring look here", 0.35, 0.35, 0.3, circle_highlight),
            ("bubble_round", "Speech bubble", "speech bubble talk say", 0.1, 0.1, 0.5, lambda: bubble("round")),
            ("bubble_think", "Thought bubble", "thought bubble think", 0.1, 0.1, 0.5, lambda: bubble("think")),
            ("bubble_shout", "Shout bubble", "shout bubble yell loud", 0.1, 0.1, 0.5, lambda: bubble("shout")),
        ]),
        ("titles", "Titles", "Genres & Arenas", "pro", [
            ("bar_slash", "Title bar – slash", "title bar banner gradient", 0.05, 0.08, 0.9, lambda: title_bar("slash")),
            ("bar_neon", "Title bar – neon", "title bar neon glow", 0.05, 0.08, 0.9, lambda: title_bar("neon")),
            ("bar_ribbon", "Title bar – ribbon", "title ribbon banner", 0.05, 0.08, 0.9, lambda: title_bar("ribbon")),
            ("lower_two_tone", "Lower third – two tone", "lower third name", 0.0, 0.78, 0.8, lambda: lower_third("two_tone")),
            ("lower_glass", "Lower third – glass", "lower third name glass", 0.02, 0.78, 0.8, lambda: lower_third("glass")),
            ("lower_angled", "Lower third – angled", "lower third name", 0.0, 0.78, 0.8, lambda: lower_third("angled")),
        ]),
        ("hype", "Hype", "Mood", "free", [
            ("new", "NEW! burst", "new burst badge", 0.65, 0.05, 0.3, lambda: burst_word("NEW!", GOLD, (255, 120, 0, 255), WHITE, (420, 420))),
            ("countdown", "3-2-1 countdown", "countdown 3 2 1 go timer animated", 0.35, 0.35, 0.3,
             ("anim", [countdown_frame(n) for n in ("3", "2", "1", "GO!")], 1000)),
            ("gg", "GG", "gg good game win", 0.3, 0.4, 0.4, lambda: word_badge("GG", GOLD, (255, 140, 0, 200))),
            ("omg", "OMG", "omg wow shock", 0.25, 0.4, 0.5, lambda: word_badge("OMG", (255, 61, 110, 255), (255, 61, 110, 180))),
            ("epic", "EPIC", "epic hype", 0.25, 0.4, 0.5, lambda: word_badge("EPIC", CYAN, (0, 120, 255, 200))),
            ("on_fire", "ON FIRE", "fire hot streak", 0.2, 0.4, 0.6,
             lambda: word_badge("ON FIRE", (255, 140, 0, 255), (255, 60, 0, 200), (900, 260))),
        ]),
        ("missions", "Missions", "Mission", "ultra", [
            ("complete", "MISSION COMPLETE", "mission complete passed win", 0.05, 0.4, 0.9,
             lambda: mission("MISSION", "COMPLETE", GOLD)),
            ("failed", "MISSION FAILED", "mission failed lose", 0.05, 0.4, 0.9, lambda: mission("MISSION", "FAILED", RED)),
            ("level_up", "LEVEL UP!", "level up rank", 0.1, 0.4, 0.8, level_up),
            ("checkpoint", "CHECKPOINT", "checkpoint flag saved", 0.1, 0.4, 0.8, checkpoint),
            ("new_record", "NEW RECORD", "new record best score", 0.05, 0.4, 0.9,
             lambda: mission("NEW", "RECORD", CYAN)),
        ]),
        ("comic", "Comic", "Fun & Retro", "ultra", [
            ("boom", "BOOM!", "boom comic explosion", 0.2, 0.3, 0.6, lambda: burst_word("BOOM!", (255, 214, 0, 255), (255, 80, 0, 255), WHITE)),
            ("wow", "WOW!", "wow comic", 0.2, 0.3, 0.6, lambda: burst_word("WOW!", (0, 200, 255, 255), (120, 60, 255, 255), WHITE)),
            ("pow", "POW!", "pow comic hit", 0.2, 0.3, 0.6, lambda: burst_word("POW!", (255, 61, 110, 255), (255, 214, 0, 255), WHITE)),
            ("border_neon", "Neon border", "border frame neon", 0, 0, 1, (lambda: border("neon")), {"stretch": True}),
            ("border_film", "Film strip border", "border frame film retro", 0, 0, 1, (lambda: border("film")), {"stretch": True}),
            ("border_comic", "Comic panel border", "border frame comic", 0, 0, 1, (lambda: border("comic")), {"stretch": True}),
        ]),
    ]


def save_item(pack_id, item):
    iid, name, tags, x, y, w, make, *extra = item
    folder = OUT / pack_id
    folder.mkdir(parents=True, exist_ok=True)
    (OUT / "thumbs" / pack_id).mkdir(parents=True, exist_ok=True)
    if isinstance(make, tuple):                       # ("anim", frames, ms per frame) -> animated PNG
        _, frames, ms = make
        path = folder / f"{iid}.png"
        frames[0].save(path, save_all=True, append_images=frames[1:], duration=ms, loop=0,
                       disposal=1, blend=0, optimize=True)   # disposal 1 = clear to transparent
        first = frames[0]
        animated = True
    else:
        first = make()
        path = folder / f"{iid}.png"
        first.save(path, optimize=True)
        animated = False
    thumb = first.copy()
    thumb.thumbnail((160, 160), Image.LANCZOS)
    thumb.save(OUT / "thumbs" / pack_id / f"{iid}.png", optimize=True)
    stretch = bool(extra and extra[0].get("stretch"))
    if not stretch:
        # default width = half the image's pixels on a 1080 px wide video -> the file is exactly 2x
        w = round(first.width / 2 / 1080, 4)
        x = round(min(x, 1 - w), 4) if x + w > 1 else x
    entry = {"id": f"{pack_id}/{iid}", "name": name, "file": f"{pack_id}/{path.name}",
             "thumb": f"thumbs/{pack_id}/{iid}.png", "tags": tags, "x": x, "y": y, "w": w,
             "width": first.width, "height": first.height, "animated": animated}
    if extra:
        entry.update(extra[0])
    if animated:
        entry["frame_ms"] = make[2]
        entry["frames"] = len(make[1])
    return entry


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = {
        "_comment": "Made by tools/make_overlays.py. Original designs. A layer refers to an item by id "
                    "(e.g. \"wanted/stars_3\"); the server finds the file here. Files are 2x resolution.",
        "categories": ["Action", "Media", "Fun & Retro", "Mission", "Mood", "Genres & Arenas", "Social", "Gaming"],
        "tiers": ["free", "pro", "ultra"],
        "packs": [],
    }
    total = 0
    for pid, name, cat, tier, items in packs():
        entries = [save_item(pid, it) for it in items]
        total += len(entries)
        manifest["packs"].append({"id": pid, "name": name, "category": cat, "tier": tier,
                                  "cover": entries[0]["thumb"], "items": entries})
        print(f"{pid:9} {len(entries)} items")
    (OUT / "packs.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False), encoding="utf-8")
    size = sum(f.stat().st_size for f in OUT.rglob("*") if f.is_file())
    print(f"{total} overlays, {size / 1024 / 1024:.1f} MB")


if __name__ == "__main__":
    main()
