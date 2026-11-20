"""Text layers (libass) and emoji stickers: manifests, ASS generation, validation, real renders, position."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fontTools.ttLib import TTFont
from pydantic import ValidationError

from app.config import ROOT
from app.library import EMOJI, FONTS, emoji_path, strip_emoji
from app.render import make_clip
from app.render.spec import RenderSpec, explain
from app.render.text import anim_parts, ass_color, ass_escape, ass_time, build_ass, text_geometry
from conftest import ffmpeg, grab_frame, video_size_and_duration

SID = "a" * 32


def spec(**kw) -> RenderSpec:
    return RenderSpec.model_validate_json(json.dumps({"source_id": SID, "start": 0, "end": 2, **kw}))


def text(**kw) -> dict:
    return {"type": "text", "lines": ["HELLO"], "font": "anton", "size": 100,
            "x": 0.1, "y": 0.1, "w": 0.5, "h": 0.1, **kw}


def bad(texts=None, layers=None) -> str:
    with pytest.raises(ValidationError) as e:
        spec(texts=texts or [], layers=layers or [])
    return explain(e.value)


@pytest.fixture(scope="module")
def black(tmp_path_factory):
    """3 s black 1920x1080 video, so text pixels are easy to find."""
    p = tmp_path_factory.mktemp("black") / "black.mp4"
    ffmpeg("-f", "lavfi", "-i", "color=black:s=1920x1080:r=25:d=3", "-c:v", "libx264", "-preset", "ultrafast",
           "-pix_fmt", "yuv420p", str(p))
    return p


# ------------------------------------------------------------------ manifests

def test_fonts_manifest():
    data = json.loads((ROOT / "static/fonts/fonts.json").read_text(encoding="utf-8"))
    ids = [f["id"] for f in data["fonts"]]
    assert len(ids) == len(set(ids)) == 8 and data["default"] in ids
    for f in data["fonts"]:
        path = ROOT / "static/fonts" / f["file"]
        assert path.exists() and (ROOT / "static/fonts" / f["license"]).exists()
        font = TTFont(path)
        os2, upm = font["OS/2"], font["head"].unitsPerEm
        # the family name libass looks for is really inside the file
        assert font["name"].getDebugName(1) == f["family"]
        assert abs(f["ratio"] - (os2.usWinAscent + os2.usWinDescent) / upm) < 1e-3
    # only font files in the libass fontsdir (it tries to load every file there)
    assert {p.suffix for p in (ROOT / "static/fonts/ttf").iterdir()} == {".ttf"}


def test_emoji_manifest():
    data = json.loads((ROOT / "static/emoji/emoji.json").read_text(encoding="utf-8"))
    ids = [e["id"] for e in data["emoji"]]
    assert len(ids) == len(set(ids)) >= 150
    for e in data["emoji"]:
        assert re.fullmatch(r"[0-9a-f_]+", e["id"]) and e["category"] in data["categories"]
        assert Path(emoji_path(e["id"])).exists()
        assert (ROOT / "static/emoji/thumbs" / f"{e['id']}.png").exists()
    with pytest.raises(KeyError):
        emoji_path("../../app/main")


def test_strip_emoji():
    assert strip_emoji("WOW 🔥🔥 it works ❤️ 👍🏽!") == "WOW  it works  !"
    assert strip_emoji("नमस्ते दुनिया") == "नमस्ते दुनिया"            # Hindi is not touched
    assert strip_emoji("Price: 5€ — “quoted” ½") == "Price: 5€ — “quoted” ½"


# ------------------------------------------------------------------ ASS helpers

def test_ass_color_time_escape():
    assert ass_color("#ff8800") == "&H000088FF"
    assert ass_color("#000000", 0.6) == "&H66000000"
    assert ass_time(0) == "0:00:00.00" and ass_time(75.256) == "0:01:15.26" and ass_time(3725.5) == "1:02:05.50"
    assert ass_escape("{x}") == "\\{x\\}"
    assert ass_escape("a\\Nb") == "a\\\u2060Nb"          # "\N" is not a line break any more
    assert "{" not in ass_escape("{\\pos(0,0)}").replace("\\{", "")


def test_build_ass_basics():
    t = spec(output={"format": "portrait"},
             texts=[text(lines=["ONE", "TWO"], size=100, color="#ff0000", outline_width=4,
                         letter_spacing=3)]).to_options(str).texts[0]
    ass = build_ass(t, 1080, 1920, 1.0, (0.0, 2.0), 2.0)
    assert "PlayResX: 1080" in ass and "PlayResY: 1920" in ass and "WrapStyle: 2" in ass
    style = next(l for l in ass.splitlines() if l.startswith("Style:")).split(",")
    assert style[1] == "vcf-anton" and abs(float(style[2]) - 100 * FONTS["anton"]["ratio"]) < 0.01
    assert style[3] == "&H000000FF" and style[13] == "3.00" and style[16] == "4.00"
    events = [l for l in ass.splitlines() if l.startswith("Dialogue")]
    assert len(events) == 2 and events[0].endswith("}ONE") and events[1].endswith("}TWO")
    # second line is exactly one line-pitch (1.1 * 100 px) below the first
    y = [float(re.search(r"\\pos\([\d.]+,([\d.]+)\)", e).group(1)) for e in events]
    assert abs(y[1] - y[0] - 110) < 0.15


def test_time_range_and_animations():
    t = spec(start=10, end=20, texts=[text(**{"from": 12, "to": 15}, anim_in="pop", anim_out="slide")]).to_options(str).texts[0]
    from app.render.layers import layer_window
    assert layer_window(t, 10, 10) == (True, (2.0, 5.0))       # source 12-15 s = clip 2-5 s
    ass = build_ass(t, 1080, 1920, 1.0, (2.0, 5.0), 10.0)
    ev = [l for l in ass.splitlines() if l.startswith("Dialogue")]
    assert [e.split(",")[1:3] for e in ev] == [["0:00:02.00", "0:00:02.30"], ["0:00:02.30", "0:00:04.70"],
                                               ["0:00:04.70", "0:00:05.00"]]
    assert "\\fscx0\\fscy0\\t(0,210,\\fscx112\\fscy112)" in ev[0]
    assert "\\move(" in ev[2] and "\\fad(0,300)" in ev[2]
    # a very short text gets shorter animations
    d, parts = anim_parts(0, 0.3, "fade", "fade")
    assert abs(d - 0.1) < 1e-9 and len(parts) == 3


def test_draft_scales_everything():
    t = spec(texts=[text(size=100, outline_width=6, box={"padding": 30})]).to_options(str).texts[0]
    full, draft = text_geometry(t, 1080, 1920, 1.0), text_geometry(t, 720, 1280, 2 / 3)
    assert abs(draft["S"] - full["S"] * 2 / 3) < 1e-6 and abs(draft["pad"] - 20) < 1e-6
    assert abs(draft["lines"][0][1] / 1280 - full["lines"][0][1] / 1920) < 1e-6


# ------------------------------------------------------------------ validation

@pytest.mark.parametrize("t,match", [
    (text(font="comic-sans"), "unknown font 'comic-sans'"),
    (text(lines=[]), "at least 1 item"),
    (text(lines=["", "  "]), "the text is empty"),
    (text(lines=["🔥🔥"]), "the text is empty"),             # only emoji -> nothing left
    (text(lines=["a\nb"]), "control characters"),
    (text(lines=["x"] * 13), "at most 12 items"),
    (text(lines=["x" * 201]), "at most 200 characters"),
    (text(size=2), "texts.0.size"),
    (text(size=500), "texts.0.size"),
    (text(color="white"), "texts.0.color"),
    (text(outline_width=31), "texts.0.outline_width"),
    (text(align="justify"), "texts.0.align"),
    (text(anim_in="spin"), "texts.0.anim_in"),
    (text(box={"padding": 999}), "texts.0.box.padding"),
    (text(**{"from": 5, "to": 1}), "'to' must be greater"),
    (text(path="C:/x.ass"), "Extra inputs are not permitted"),
])
def test_bad_text(t, match):
    assert match in bad(texts=[t])


def test_too_many_texts():
    assert "at most 15 items" in bad(texts=[text()] * 16)


@pytest.mark.parametrize("emoji,match", [("ffff", "unknown emoji"), ("../../x", "String should match pattern")])
def test_bad_emoji(emoji, match):
    assert match in bad(layers=[{"type": "emoji", "emoji": emoji, "x": 0, "y": 0, "w": .1, "h": .1}])


def test_emoji_is_removed_from_text_lines():
    t = spec(texts=[text(lines=["GG 🔥", "🎮 WIN"])]).texts[0]
    assert t.lines == ["GG ", " WIN"]


# ------------------------------------------------------------------ real renders

def render(src, tmp_path, name="t.mp4", **kw):
    o = spec(**kw).to_options(str)
    out = tmp_path / name
    make_clip(str(src), str(out), o)
    return out


@pytest.mark.parametrize("font", sorted(FONTS))
def test_every_font_renders_english(black, tmp_path, font):
    out = render(black, tmp_path, output={"format": "landscape", "quality": "draft"},
                 texts=[text(font=font, lines=["Hello World 123!"], size=80, w=0.8, h=0.2)])
    assert video_size_and_duration(out)[:2] == (1280, 720)


def test_hindi_renders(black, tmp_path):
    out = render(black, tmp_path, output={"format": "landscape"},
                 texts=[text(font="noto-devanagari-700", lines=["नमस्ते दुनिया", "हिंदी टेक्स्ट 123"], size=90,
                             color="#ffffff", x=0.1, y=0.3, w=0.8, h=0.3)])
    f = grab_frame(out, 1, tmp_path / "f.png")
    lit = sum(1 for p in f.crop((192, 324, 1728, 648)).get_flattened_data() if min(p) > 200)
    assert lit > 5000          # plenty of white text pixels


def test_everything_together(assets, tmp_path):
    """Box + outline + shadow + every animation + emoji + layers + logo, all formats, draft."""
    for fmt in ("portrait", "square", "landscape"):
        out = render(assets["landscape"], tmp_path, f"{fmt}.mp4", start=1, end=3.5,
                     output={"format": fmt, "quality": "draft"},
                     layers=[{"type": "emoji", "emoji": "1f525", "x": 0.8, "y": 0.05, "w": 0.15, "h": 0.08}],
                     texts=[text(lines=["WAIT", "FOR IT"], font="montserrat-900", outline_width=6,
                                 shadow={"distance": 8}, box={"color": "#ff3d6e", "padding": 30},
                                 anim_in="pop", anim_out="fade", w=0.6, h=0.3),
                            text(lines=["Lower third"], font="poppins-700", size=60, y=0.8, h=0.08,
                                 align="left", anim_in="slide", anim_out="slide", **{"from": 2, "to": 3}),
                            text(lines=["{braces} \\N back\\slash"], font="bangers", size=50, y=0.5, h=0.06,
                                 anim_in="fade")])
        w, h, dur = video_size_and_duration(out)
        assert abs(dur - 2.5) < 0.15


def test_text_position_matches_the_layout_maths(black, tmp_path):
    """
    The browser preview places text with the same maths (text_geometry). Here we check the
    REAL libass output against it: glyph top / bottom / left edge within 2 % of the frame.
    """
    t = text(lines=["HHHH"], font="anton", size=200, color="#ff0000", align="left", x=0.1, y=0.2, w=0.5, h=0.3)
    out = render(black, tmp_path, output={"format": "landscape"}, texts=[t])
    f = grab_frame(out, 1, tmp_path / "f.png")
    W, H = f.size
    red = [(x, y) for y in range(0, H, 2) for x in range(0, W, 2) if (lambda p: p[0] > 150 and p[1] < 80)(f.getpixel((x, y)))]
    xs, ys = [p[0] for p in red], [p[1] for p in red]

    item = spec(texts=[t]).to_options(str).texts[0]
    geo = text_geometry(item, W, H)
    anchor_x, center_y = geo["lines"][0]
    S, F = geo["S"], FONTS["anton"]
    baseline = center_y - (F["asc"] + F["desc"]) * S / 2 + F["asc"] * S
    cap_top = baseline - F["cap"] * S
    font = TTFont(ROOT / "static/fonts" / F["file"])
    lsb = font["hmtx"]["H"][1] / font["head"].unitsPerEm * S       # left side bearing of "H"

    assert abs(min(ys) - cap_top) / H < 0.02
    assert abs(max(ys) - baseline) / H < 0.02
    assert abs(min(xs) - (anchor_x + lsb)) / W < 0.02


def test_text_only_inside_its_time_range(black, tmp_path):
    out = render(black, tmp_path, end=3, output={"format": "landscape"},
                 texts=[text(lines=["XXXX"], color="#00ff00", **{"from": 1, "to": 2})])
    lit = lambda t: sum(1 for p in grab_frame(out, t, tmp_path / f"{t}.png").crop((192, 108, 1152, 400)).get_flattened_data()
                        if p[1] > 150 and p[0] < 100)
    assert lit(0.5) == 0 and lit(1.5) > 1000 and lit(2.5) == 0


def test_emoji_sticker_pixels(black, tmp_path):
    out = render(black, tmp_path, output={"format": "square"},
                 layers=[{"type": "emoji", "emoji": "1f7e2", "x": 0.4, "y": 0.4, "w": 0.2, "h": 0.2}])   # green circle
    p = grab_frame(out, 1, tmp_path / "f.png").getpixel((540, 540))
    assert p[1] > 150 and p[1] > p[0] + 30 and p[1] > p[2] + 60     # Noto's soft green (~124, 179, 66)


def test_text_files_are_cleaned_up(black, tmp_path):
    render(black, tmp_path, texts=[text(box={"color": "#000000"})])
    tmp = ROOT / "storage" / "tmp"
    assert not tmp.exists() or not any(tmp.iterdir())
