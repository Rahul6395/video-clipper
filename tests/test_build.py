"""build_command() output for each layer type, time-range conversion, and old commands unchanged."""

from __future__ import annotations

import re

import pytest
from PIL import Image

from app.clipper import (ClipOptions, Layer, VideoInfo, blur_radius, build_command, hide_box,
                         layer_window, parse_layers)

INFO = VideoInfo(width=1920, height=1080, duration=10.0, has_audio=True)


def graph(cmd: list[str]) -> str:
    return cmd[cmd.index("-filter_complex") + 1]


def build(tmp_path, layers=None, **kw):
    o = ClipOptions(start=kw.pop("start", 2), end=kw.pop("end", 6), layers=layers or [], **kw)
    return build_command("in.mp4", str(tmp_path / "out.mp4"), o, INFO, work_dir=str(tmp_path))


# ------------------------------------------------------------------ old behaviour

def test_no_layers_portrait_cover_logo_frame_is_unchanged(tmp_path):
    """Exactly the filter graph the app built before layers existed."""
    cmd, dur = build(tmp_path, format="portrait", mode="cover",
                     logo_path="logo.png", frame_path="frame.png")
    assert dur == 4
    assert cmd[:12] == ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                        "-ss", "2.000", "-t", "4.000", "-i", "in.mp4", "-i"]
    assert cmd[11:15] == ["-i", "frame.png", "-i", "logo.png"]
    assert graph(cmd) == (
        "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920:(iw-ow)*0.5:(ih-oh)*0.5,setsar=1[base];"
        "[1:v]scale=1080:1920,format=rgba[frm];[base][frm]overlay=0:0[v_frm];"
        "[2:v]scale=194:-1,format=rgba,colorchannelmixer=aa=1[lg];"
        "[v_frm][lg]overlay=W-w-42:42[v_logo];[v_logo]format=yuv420p[vout]")


def test_no_layers_blur_mode_is_unchanged(tmp_path):
    cmd, _ = build(tmp_path, format="portrait", mode="blur")
    assert graph(cmd) == (
        "[0:v]split=2[bgsrc][fgsrc];"
        "[bgsrc]scale=134:240:force_original_aspect_ratio=increase,crop=134:240,"
        "boxblur=8:2,eq=brightness=-0.06,scale=1080:1920,setsar=1[bg];"
        "[fgsrc]scale=1080:1920:force_original_aspect_ratio=decrease,setsar=1[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2[base];[base]format=yuv420p[vout]")


# ------------------------------------------------------------------ hide areas

def hide(effect, **kw):
    return Layer(type="hide", effect=effect, x=0.5, y=0.25, w=0.25, h=0.5, **kw)


def test_hide_blur(tmp_path):
    g = graph(build(tmp_path, [hide("blur")])[0])
    # 0.5*1920=960, 0.25*1080=270, 0.25*1920=480, 0.5*1080=540
    lr, cr = blur_radius(480, 540)
    assert g.startswith("[0:v]split=2[h0m][h0c];"
                        f"[h0c]crop=480:540:960:270,boxblur={lr}:2:{cr}:2[h0b];"
                        "[h0m][h0b]overlay=960:270[h0];[h0]scale=1080:1920")


def test_hide_pixelate_uses_neighbor_and_not_pixelize(tmp_path):
    g = graph(build(tmp_path, [hide("pixelate")])[0])
    assert "[h0c]crop=480:540:960:270,scale=30:33:flags=neighbor,scale=480:540:flags=neighbor[h0b]" in g
    assert "pixelize" not in g


def test_hide_solid(tmp_path):
    g = graph(build(tmp_path, [hide("solid", fill="#ff8800", opacity=0.5)])[0])
    assert g.startswith("[0:v]drawbox=x=960:y=270:w=480:h=540:color=0xff8800@0.5:t=fill[h0];[h0]")


def test_hide_remove_is_clamped_inside_the_frame(tmp_path):
    # a box touching all four edges must be pulled 1px inside for delogo
    layer = Layer(type="hide", effect="remove", x=0, y=0, w=1, h=1)
    g = graph(build(tmp_path, [layer])[0])
    assert g.startswith("[0:v]delogo=x=1:y=1:w=1918:h=1078[h0];")


def test_hide_areas_run_before_reframe_and_in_order(tmp_path):
    g = graph(build(tmp_path, [hide("solid"), hide("blur")], mode="blur")[0])
    assert g.index("drawbox") < g.index("boxblur=") < g.index("[bgsrc]")
    assert "[h1]split=2[bgsrc][fgsrc]" in g   # blurred background also gets the hidden source


def test_hide_box_stays_inside_odd_sized_frames():
    x, y, w, h = hide_box(Layer(type="hide", x=0.99, y=0.99, w=0.01, h=0.01), 1081, 721)
    assert x + w <= 1081 and y + h <= 721 and w >= 2 and h >= 2


def test_blur_radius_respects_ffmpeg_limits():
    for w, h in [(2, 2), (10, 4), (480, 540), (2000, 2000)]:
        lr, cr = blur_radius(w, h)
        assert 0 <= lr <= min(w, h) / 2 and 0 <= cr <= min(w, h) / 4


# ------------------------------------------------------------------ shapes + images

def test_shape_layer_png_and_overlay(tmp_path):
    shape = Layer(type="shape", shape="rounded", x=0.05, y=0.8, w=0.9, h=0.12,
                  fill="#000000", opacity=0.6, radius=0.3, border="#ffffff", border_width=4)
    cmd, _ = build(tmp_path, [shape], format="portrait")
    png = tmp_path / "out_layer_0.png"
    assert cmd[cmd.index(str(png)) - 1] == "-i"
    im = Image.open(png)
    assert im.size == (972, 230) and im.mode == "RGBA"       # 0.9*1080, 0.12*1920
    assert im.getpixel((0, 0))[3] < 40                      # rounded corner is (almost) see-through
    assert im.getpixel((486, 115)) == (0, 0, 0, 153)        # fill at 60 %
    assert min(im.getpixel((486, 1))[:3]) >= 250            # white border
    g = graph(cmd)
    assert "[1:v]format=rgba[ly0];[base][ly0]overlay=54:1536[v_ly0];[v_ly0]format=yuv420p[vout]" in g


def test_ellipse_and_rect_shapes(tmp_path):
    shapes = [Layer(type="shape", shape="ellipse", x=0, y=0, w=0.5, h=0.5, fill="#ff0000"),
              Layer(type="shape", shape="rect", x=0.5, y=0.5, w=0.5, h=0.5, fill="#00ff00")]
    build(tmp_path, shapes, format="square")
    ell = Image.open(tmp_path / "out_layer_0.png")
    rect = Image.open(tmp_path / "out_layer_1.png")
    assert ell.getpixel((0, 0))[3] == 0 and ell.getpixel((270, 270)) == (255, 0, 0, 255)
    assert rect.getpixel((0, 0)) == (0, 255, 0, 255)


def test_image_layer(tmp_path, assets):
    img = Layer(type="image", image_path=str(assets["png"]), x=0.7, y=0.05, w=0.25, h=0.1, opacity=0.5)
    cmd, _ = build(tmp_path, [img], format="landscape")
    im = Image.open(tmp_path / "out_layer_0.png")
    assert im.size == (480, 108)
    assert im.getpixel((240, 54)) == (255, 0, 0, 128)    # red circle at 50 % opacity
    assert "[base][ly0]overlay=1344:54[v_ly0]" in graph(cmd)


def test_render_order_layers_then_frame_then_logo(tmp_path, assets):
    layers = [Layer(type="shape", x=0, y=0, w=0.1, h=0.1),
              Layer(type="image", image_path=str(assets["png"]), x=0.2, y=0.2, w=0.1, h=0.1),
              Layer(type="hide", effect="blur", x=0, y=0, w=0.1, h=0.1)]
    cmd, _ = build(tmp_path, layers, logo_path="logo.png", frame_path="frame.png")
    # inputs: 0 video, 1 frame, 2 logo, 3 + 4 = layer PNGs
    assert [cmd[i + 1] for i, a in enumerate(cmd) if a == "-i"][1:3] == ["frame.png", "logo.png"]
    g = graph(cmd)
    order = [g.index(s) for s in ("boxblur=", "[base][ly0]", "[v_ly0][ly1]", "[v_ly1][frm]", "[v_frm][lg]")]
    assert order == sorted(order)
    assert "[3:v]format=rgba[ly0]" in g and "[4:v]format=rgba[ly1]" in g


def test_arguments_stay_a_list_without_shell_quoting(tmp_path):
    cmd, _ = build(tmp_path, [hide("blur", start=3, end=4)])
    assert isinstance(cmd, list) and all(isinstance(a, str) for a in cmd)


# ------------------------------------------------------------------ time ranges

@pytest.mark.parametrize("t_from,t_to,expected", [
    (None, None, (True, None)),          # whole clip
    (3, 5, (True, (1.0, 3.0))),          # clip starts at 2 -> 1..3
    (0, 3, (True, (0.0, 1.0))),          # starts before the clip
    (5, 9, (True, (3.0, 4.0))),          # ends after the clip (clip is 4 s)
    (0, 9, (True, None)),                # covers the whole clip
    (None, 4, (True, (0.0, 2.0))),       # only "to"
    (4, None, (True, (2.0, 4.0))),       # only "from"
    (0, 1.5, (False, None)),             # completely before the clip
    (6.5, 8, (False, None)),             # completely after the clip
    (0, 2, (False, None)),               # ends exactly where the clip starts
])
def test_layer_window(t_from, t_to, expected):
    layer = Layer(type="hide", x=0, y=0, w=0.1, h=0.1, start=t_from, end=t_to)
    assert layer_window(layer, 2.0, 4.0) == expected


def test_time_range_becomes_enable_between(tmp_path):
    layers = [hide("solid", start=3.25, end=5.5),
              Layer(type="shape", x=0, y=0, w=0.1, h=0.1, start=2.5, end=3)]
    g = graph(build(tmp_path, layers)[0])
    assert "t=fill:enable='between(t,1.250,3.500)'[h0]" in g
    assert "overlay=0:0:enable='between(t,0.500,1.000)'[v_ly0]" in g


def test_layers_outside_the_clip_are_skipped(tmp_path):
    layers = [hide("solid", start=7, end=9), Layer(type="shape", x=0, y=0, w=0.1, h=0.1, start=0, end=1)]
    cmd, _ = build(tmp_path, layers)
    g = graph(cmd)
    assert "drawbox" not in g and "ly0" not in g
    assert not list(tmp_path.glob("*_layer_*.png"))


def test_example_from_the_spec_parses_and_builds(tmp_path, assets):
    layers = parse_layers(
        '[{"type":"hide","effect":"blur","x":0.68,"y":0.04,"w":0.30,"h":0.28,"from":null,"to":null},'
        '{"type":"shape","shape":"rounded","x":0.05,"y":0.80,"w":0.90,"h":0.12,"fill":"#000000",'
        '"opacity":0.6,"radius":0.3,"border":"#ffffff","border_width":0},'
        '{"type":"image","image":"layer_image_0","x":0.70,"y":0.05,"w":0.25,"h":0.10,"opacity":1}]',
        {"layer_image_0": str(assets["png"])})
    cmd, _ = build(tmp_path, layers)
    assert re.search(r"\[v_ly0\]\[ly1\]overlay=\d+:\d+\[v_ly1\]", graph(cmd))
