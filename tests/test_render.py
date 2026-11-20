"""
Real ffmpeg runs: every hide effect, a shape layer and an image layer, in every size and fill mode.
Checks exit code (make_clip raises on failure), output size, duration, and real pixels.
"""

from __future__ import annotations

import pytest

from app.clipper import FORMATS, ClipOptions, Layer, hide_box, make_clip
from conftest import WATERMARK, WATERMARK_HIDE, grab_frame, video_size_and_duration

START, END = 2.0, 3.5          # short clips keep the test run fast
CLIP = END - START


def opts(**kw) -> ClipOptions:
    return ClipOptions(start=kw.pop("start", START), end=kw.pop("end", END), preset="ultrafast", **kw)


def render(assets, tmp_path, name="out.mp4", src="landscape", **kw):
    out = tmp_path / name
    make_clip(str(assets[src]), str(out), opts(**kw))   # raises ClipError if ffmpeg fails
    return out


def white_fraction(img, box) -> float:
    """Share of pixels in box (x, y, w, h) that are (almost) pure white."""
    x, y, w, h = box
    px = list(img.crop((x, y, x + w, y + h)).get_flattened_data())
    return sum(1 for p in px if min(p) >= 250) / len(px)


LAYER_CASES = {
    "hide-blur": lambda a: [Layer(type="hide", effect="blur", **WATERMARK_HIDE)],
    "hide-pixelate": lambda a: [Layer(type="hide", effect="pixelate", **WATERMARK_HIDE)],
    "hide-solid": lambda a: [Layer(type="hide", effect="solid", fill="#202020", opacity=1, **WATERMARK_HIDE)],
    "hide-remove": lambda a: [Layer(type="hide", effect="remove", **WATERMARK_HIDE)],
    "shape": lambda a: [Layer(type="shape", shape="rounded", x=0.05, y=0.8, w=0.9, h=0.12, fill="#000000",
                              opacity=0.6, radius=0.3, border="#ffffff", border_width=4)],
    "image": lambda a: [Layer(type="image", image_path=str(a["png"]), x=0.7, y=0.05, w=0.25, h=0.1,
                              opacity=0.8)],
}


# ------------------------------------------------------------------ the big matrix

@pytest.mark.parametrize("case", list(LAYER_CASES))
@pytest.mark.parametrize("fmt", ["portrait", "square", "landscape"])
@pytest.mark.parametrize("mode", ["cover", "blur", "fit"])
def test_layer_renders_in_every_format_and_mode(assets, tmp_path, case, fmt, mode):
    out = render(assets, tmp_path, format=fmt, mode=mode, layers=LAYER_CASES[case](assets))
    w, h, dur = video_size_and_duration(out)
    assert (w, h) == FORMATS[fmt]
    assert abs(dur - CLIP) < 0.15


def test_all_layers_together_with_logo_and_frame(assets, tmp_path):
    layers = [l for make in LAYER_CASES.values() for l in make(assets)]
    out = render(assets, tmp_path, format="portrait", mode="blur", layers=layers,
                 logo_path=str(assets["png"]), frame_path=str(assets["png"]))
    assert video_size_and_duration(out)[:2] == (1080, 1920)


def test_portrait_source_with_layers(assets, tmp_path):
    layers = [Layer(type="hide", effect="pixelate", x=0.1, y=0.1, w=0.5, h=0.2),
              Layer(type="shape", shape="ellipse", x=0.4, y=0.4, w=0.2, h=0.2, fill="#ff0000")]
    for fmt in ("portrait", "square", "landscape", "original"):
        out = render(assets, tmp_path, f"{fmt}.mp4", src="portrait", format=fmt, mode="blur", layers=layers)
        w, h, dur = video_size_and_duration(out)
        assert (w, h) == (FORMATS[fmt] or (720, 1280)) and abs(dur - CLIP) < 0.15


# ------------------------------------------------------------------ the watermark is really gone

def test_watermark_is_pure_white_without_hide_area(assets, tmp_path):
    """Control: proves the check below would notice the watermark."""
    out = render(assets, tmp_path, format="landscape", mode="cover")
    frame = grab_frame(out, 0.5, tmp_path / "f.png")
    assert white_fraction(frame, WATERMARK) > 0.95


@pytest.mark.parametrize("effect", ["blur", "solid", "remove"])
def test_hide_area_removes_the_watermark(assets, tmp_path, effect):
    layer = Layer(type="hide", effect=effect, fill="#000000", **WATERMARK_HIDE)
    # landscape cover of a 1920x1080 source = same pixels, so the watermark box is unchanged
    out = render(assets, tmp_path, format="landscape", mode="cover", layers=[layer])
    frame = grab_frame(out, 0.5, tmp_path / "f.png")
    frac = white_fraction(frame, WATERMARK)
    print(f"{effect}: {frac:.1%} of the watermark pixels are still pure white")
    assert frac < 0.05


def test_pixelate_turns_the_area_into_blocks(assets, tmp_path):
    """
    Pixelate keeps the average colour of each block, so a FLAT white box bigger than one block
    stays white (that is what pixelation does). What it must do is destroy detail: every
    block inside the hide area is one flat colour, and the watermark's edges snap to the blocks.
    """
    layer = Layer(type="hide", effect="pixelate", **WATERMARK_HIDE)
    out = render(assets, tmp_path, format="landscape", mode="cover", layers=[layer])
    frame = grab_frame(out, 0.5, tmp_path / "f.png")
    x, y, w, h = hide_box(layer, 1920, 1080)
    nx, ny = w // 16, h // 16
    for i in range(nx):
        for j in range(ny):
            # the inner part of each block (h264 softens the block edges a little)
            x0, x1 = x + i * w // nx + 3, x + (i + 1) * w // nx - 3
            y0, y1 = y + j * h // ny + 2, y + (j + 1) * h // ny - 2
            if x1 <= x0 or y1 <= y0:
                continue
            cell = frame.crop((x0, y0, x1, y1))
            spread = max(hi - lo for lo, hi in cell.getextrema())
            assert spread < 40, f"block {i},{j} is not flat (spread {spread})"


def test_hide_area_follows_content_in_portrait_crop(assets, tmp_path):
    """crop_pos=1 keeps the right side, where the watermark is. It must still be hidden."""
    layer = Layer(type="hide", effect="solid", fill="#000000", **WATERMARK_HIDE)
    out = render(assets, tmp_path, format="portrait", mode="cover", crop_pos=1.0, layers=[layer])
    frame = grab_frame(out, 0.5, tmp_path / "f.png")
    # source 1920x1080 -> scaled to 3413x1920 (x 16/9), right-most 1080 px kept
    k = 1920 / 1080
    x0 = 3413 - 1080
    wx, wy, ww, wh = WATERMARK
    box = (int(wx * k) - x0 + 10, int(wy * k) + 10, int(ww * k) - 20, int(wh * k) - 20)
    assert white_fraction(frame, box) < 0.01
    assert max(frame.getpixel((box[0] + box[2] // 2, box[1] + box[3] // 2))) < 30


# ------------------------------------------------------------------ time ranges, pixels

def test_time_range_only_shows_layer_between_from_and_to(assets, tmp_path):
    # black box from source second 2.5 to 3.0  ->  clip seconds 0.5 .. 1.0
    # (top-left of testsrc2 is a bright yellow gradient, so black is easy to spot)
    layer = Layer(type="hide", effect="solid", fill="#000000", x=0.02, y=0.02, w=0.1, h=0.1, start=2.5, end=3.0)
    out = render(assets, tmp_path, format="landscape", mode="cover", layers=[layer])
    is_black = lambda t: max(grab_frame(out, t, tmp_path / f"t{t}.png").getpixel((134, 76))) < 40
    assert not is_black(0.2) and is_black(0.75) and not is_black(1.3)


def test_shape_and_image_pixels_land_where_expected(assets, tmp_path):
    layers = [Layer(type="shape", shape="rect", x=0.1, y=0.1, w=0.2, h=0.2, fill="#00ff00"),
              Layer(type="image", image_path=str(assets["png"]), x=0.5, y=0.5, w=0.2, h=0.2)]
    out = render(assets, tmp_path, format="square", mode="fit", layers=layers)
    f = grab_frame(out, 0.5, tmp_path / "f.png")
    g = f.getpixel((216, 216))                      # centre of the green rect (0.2*1080)
    assert g[1] > 200 and g[0] < 60 and g[2] < 60
    r = f.getpixel((648, 648))                      # centre of the red circle image
    assert r[0] > 200 and r[1] < 60 and r[2] < 60


def test_layers_on_top_use_panel_order(assets, tmp_path):
    """The second (higher) shape must cover the first one."""
    layers = [Layer(type="shape", x=0.4, y=0.4, w=0.2, h=0.2, fill="#ff0000"),
              Layer(type="shape", x=0.4, y=0.4, w=0.2, h=0.2, fill="#0000ff")]
    out = render(assets, tmp_path, format="square", mode="cover", layers=layers)
    p = grab_frame(out, 0.5, tmp_path / "f.png").getpixel((540, 540))
    assert p[2] > 200 and p[0] < 60


# ------------------------------------------------------------------ old features, no layers

@pytest.mark.parametrize("fmt", list(FORMATS))
@pytest.mark.parametrize("mode", ["cover", "blur", "fit"])
def test_old_features_without_layers(assets, tmp_path, fmt, mode):
    out = render(assets, tmp_path, format=fmt, mode=mode, crop_pos=0.2,
                 logo_path=str(assets["png"]), logo_pos="bottom-left", logo_size=0.2, logo_opacity=0.7,
                 frame_path=str(assets["png"]))
    w, h, dur = video_size_and_duration(out)
    assert (w, h) == (FORMATS[fmt] or (1920, 1080)) and abs(dur - CLIP) < 0.15


def test_mute_removes_audio(assets, tmp_path):
    from conftest import ffprobe_json
    out = render(assets, tmp_path, mute=True)
    kinds = {s["codec_type"] for s in ffprobe_json(out)["streams"]}
    assert kinds == {"video"}
    out2 = render(assets, tmp_path, "sound.mp4")
    assert "audio" in {s["codec_type"] for s in ffprobe_json(out2)["streams"]}


def test_cli_with_layers_file(assets, tmp_path):
    import json
    import subprocess
    import sys
    from conftest import ROOT
    (tmp_path / "sticker.png").write_bytes(assets["png"].read_bytes())
    lf = tmp_path / "layers.json"
    lf.write_text(json.dumps([
        {"type": "hide", "effect": "remove", "x": 0.8, "y": 0.03, "w": 0.18, "h": 0.15},
        {"type": "image", "image": "sticker.png", "x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}]))
    out = tmp_path / "cli.mp4"
    r = subprocess.run([sys.executable, "-m", "app.clipper", str(assets["landscape"]), str(out),
                        "--start", "1", "--end", "2", "--format", "square", "--layers", str(lf)],
                       cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert video_size_and_duration(out)[:2] == (1080, 1080)
    assert not list(tmp_path.glob("cli_layer_*.png"))   # temporary PNGs are cleaned up

    bad = tmp_path / "bad.json"
    bad.write_text('[{"type":"hide","effect":"melt","x":0,"y":0,"w":0.1,"h":0.1}]')
    r = subprocess.run([sys.executable, "-m", "app.clipper", str(assets["landscape"]), str(out),
                        "--start", "1", "--end", "2", "--layers", str(bad)],
                       cwd=ROOT, capture_output=True, text=True)
    assert r.returncode != 0 and "unknown effect 'melt'" in r.stderr
