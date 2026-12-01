"""
Thumbnails for a clip: the best frames (candidates) and the thumbnail render.

Candidates: the clip is decoded at 3 frames/s, 480 px wide (ffmpeg only decodes; OpenCV + numpy
score). Every frame gets
    sharp       Laplacian variance (blurry / motion-blurred frames score low)
    bright      not too dark, not burnt out
    face        the biggest clear face (size x confidence, YuNet – the facecam detector)
    expression  a weak hint: mouth width / eye distance of that face (a big smile or shout is wider).
                YuNet only gives 5 points (eyes, nose, mouth corners): it can NOT see an open
                mouth or wide eyes, so this counts little.
    cut         away from scene cuts (a frame next to a cut is often half of two shots)
and score = 100 x the weighted sum (WEIGHTS), x 0.05 for a black frame, x 0.1 for a blurry one, so
those are never on top. The best 6, at least 2 s apart, are returned.

Render: the SAME render pipeline as the videos (app/render/builder.py) makes one frame:
    the still frame (brightness / contrast / saturation applied with Pillow)
    -> pan / zoom crop ("full" layout) -> face zoom box + stickers (image / emoji / overlay layers)
    -> logo -> the thumbnail text (libass, the same fonts as the text layers)
The last filter gives RGB instead of yuv420p (sharp coloured edges) and the frame is saved as PNG.
The JPG is saved with Pillow, quality 92 and lower step by step until it is under the size limit.
"""

from __future__ import annotations

import io
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Callable, Literal, Optional, Union

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageEnhance
from pydantic import Field, model_validator

from ..config import ROOT
from ..detect.facecam import _yunet_model
from ..render.builder import build_command
from ..render.core import VideoInfo
from ..render.spec import Color, EmojiLayer, ImageLayer, Logo, OverlayLayer, Region, RenderSpec, Strict, TextLayer

SIZES = {"1080x1920": ("portrait", "high", (1080, 1920)), "1280x720": ("landscape", "draft", (1280, 720))}
WEIGHTS = {"sharp": 0.30, "bright": 0.20, "face": 0.30, "expression": 0.10, "cut": 0.10}
SAMPLE_FPS = 3
WORK_W = 480
FACE_ASSET = "f" * 32          # the face zoom box is an image layer with this (made-up) asset id
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0   # no console window pops up on Windows


class ThumbError(Exception):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


# ------------------------------------------------------------------ the spec (from the browser)

class Adjust(Strict):
    brightness: Annotated[float, Field(ge=0.5, le=1.5)] = 1.0
    contrast: Annotated[float, Field(ge=0.5, le=1.5)] = 1.0
    saturation: Annotated[float, Field(ge=0.0, le=2.0)] = 1.0


class FaceZoom(Strict):
    """The facecam (region of the source) zoomed into a big box on one side."""
    region: Region
    side: Literal["left", "right"] = "right"
    size: Annotated[float, Field(ge=0.2, le=0.7)] = 0.45     # box width, fraction of the thumbnail width
    border: Color = "#ffffff"


class ThumbSize(Strict):
    crop: Region                                               # pan / zoom: the part of the frame shown
    texts: Annotated[list[TextLayer], Field(max_length=3)] = []
    layers: Annotated[list[Annotated[Union[ImageLayer, EmojiLayer, OverlayLayer], Field(discriminator="type")]],
                      Field(max_length=10)] = []
    logo: Optional[Logo] = None
    face: Optional[FaceZoom] = None


class ThumbSpec(Strict):
    t: Annotated[float, Field(ge=0)]                           # source-video seconds
    adjust: Adjust = Adjust()
    sizes: dict[Literal["1080x1920", "1280x720"], ThumbSize]

    @model_validator(mode="after")
    def _some(self):
        if not self.sizes:
            raise ValueError("sizes: give at least one of 1080x1920, 1280x720")
        return self


# ------------------------------------------------------------------ candidates

def _decode(src: str, start: float, end: float, iw: int, ih: int, fps: float = SAMPLE_FPS, width: int = WORK_W):
    """(t, BGR frame) at `fps` frames per second over [start, end]. ffmpeg only decodes (raw bytes on a pipe)."""
    w = width - width % 2
    h = max(2, int(round(w * ih / iw / 2)) * 2)
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}",
           "-i", src, "-vf", f"fps={fps},scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-an", "pipe:1"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
    size, i = w * h * 3, 0
    try:
        while True:
            buf = p.stdout.read(size)
            if len(buf) < size:
                break
            yield start + (i + 0.5) / fps, np.frombuffer(buf, np.uint8).reshape(h, w, 3)
            i += 1
    finally:
        p.stdout.close()
        p.wait(timeout=30)


def _face_detector(w: int, h: int):
    model = _yunet_model()
    if not model:
        return None
    return cv2.FaceDetectorYN.create(str(model), "", (w, h), 0.6, 0.3, 20)


def score_frame(img: np.ndarray, det) -> dict:
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    lap = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    mean = float(gray.mean())
    out = {"lap": lap, "mean": mean, "gray": gray,
           "sharp": min(1.0, math.log10(lap + 1) / 3.0),            # var 1000 -> 1.0, 10 -> 0.35
           "bright": max(0.0, 1 - abs(mean - 125) / 125),
           "face": 0.0, "expression": 0.0, "face_box": None}
    if det is not None:
        h, w = gray.shape
        _, faces = det.detect(img)
        if faces is not None and len(faces):
            f = max(faces, key=lambda f: f[2] * f[3] * f[14])
            area = float(f[2] * f[3]) / (w * h)
            # a webcam face in a stream is small: ~1.5 % of the frame already counts as a big clear face
            out["face"] = min(1.0, math.sqrt(area) * 8) * float(f[14])
            eye = math.dist((f[4], f[5]), (f[6], f[7]))
            mouth = math.dist((f[10], f[11]), (f[12], f[13]))
            if eye > 1:
                out["expression"] = min(1.0, max(0.0, (mouth / eye - 0.85) / 0.5))
            out["face_box"] = [round(float(f[0]) / w, 4), round(float(f[1]) / h, 4),
                               round(float(f[2]) / w, 4), round(float(f[3]) / h, 4)]
    return out


def candidates(src: str, start: float, end: float, iw: int, ih: int, n: int = 6, gap: float = 2.0) -> list[dict]:
    """The best n frames of [start, end], best first, at least `gap` seconds apart."""
    frames, det = [], None
    for t, img in _decode(src, start, end, iw, ih):
        if det is None:
            det = _face_detector(img.shape[1], img.shape[0]) or False
        s = score_frame(img, det or None)
        frames.append((t, s))
    if not frames:
        raise ThumbError("No frames could be read from this clip", 500)
    # scene cuts: a big change from the previous sampled frame
    diffs = [0.0] + [float(np.abs(frames[i][1]["gray"].astype(np.int16) - frames[i - 1][1]["gray"]).mean())
                     for i in range(1, len(frames))]
    cuts = [frames[i][0] for i, d in enumerate(diffs) if d > 40]
    scored = []
    for t, s in frames:
        near = min((abs(t - c) for c in cuts), default=99.0)
        s["cut"] = 1.0 if near > 0.7 else 0.3
        score = 100 * sum(WEIGHTS[k] * s[k] for k in WEIGHTS)
        black, blurry = s["mean"] < 25, s["lap"] < 15
        if black:
            score *= 0.05
        if blurry:
            score *= 0.1
        scored.append({"t": round(t, 2), "score": round(score, 1),
                       **{k: round(s[k], 3) for k in WEIGHTS}, "black": black, "blurry": blurry,
                       "face_box": s["face_box"]})
    scored.sort(key=lambda c: -c["score"])
    best = []
    for c in scored:
        if all(abs(c["t"] - b["t"]) >= gap for b in best):
            best.append(c)
        if len(best) == n:
            break
    return best


# ------------------------------------------------------------------ render

def _still(src: str, t: float, out: Path) -> Path:
    """The full-size frame at t, as PNG (cached)."""
    if out.exists():
        return out
    tmp = out.with_suffix(".tmp.png")
    for seek in (t, max(0.0, t - 1.0)):
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{seek:.3f}", "-i", src,
                        "-frames:v", "1", str(tmp)], capture_output=True, timeout=60, creationflags=NO_WINDOW)
        if tmp.exists() and tmp.stat().st_size:
            os.replace(tmp, out)
            return out
    raise ThumbError("Could not read the frame at this time", 500)


def face_box_png(img: Image.Image, fz: FaceZoom, W: int, H: int, out: Path) -> dict:
    """The face zoom box (rounded, with a border) as a PNG + where it goes (fractions of W x H)."""
    iw, ih = img.size
    r = fz.region
    crop = img.crop((round(r.x * iw), round(r.y * ih), round((r.x + r.w) * iw), round((r.y + r.h) * ih)))
    bw = round(fz.size * W)
    bh = min(round(bw * crop.height / max(1, crop.width)), round(0.6 * H))
    bw = min(bw, round(bh * crop.width / max(1, crop.height))) if bh == round(0.6 * H) else bw
    face = crop.resize((max(2, bw), max(2, bh)), Image.LANCZOS).convert("RGBA")
    radius, border = max(4, bw // 12), max(4, bw // 60)
    mask = Image.new("L", face.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, face.width - 1, face.height - 1), radius, fill=255)
    box = Image.new("RGBA", face.size, (0, 0, 0, 0))
    box.paste(face, (0, 0), mask)
    ImageDraw.Draw(box).rounded_rectangle((0, 0, face.width - 1, face.height - 1), radius, outline=fz.border, width=border)
    box.save(out)
    m = 0.04
    x = m if fz.side == "left" else 1 - m - face.width / W
    y = 1 - m * W / H - face.height / H
    return {"type": "image", "asset_id": FACE_ASSET, "x": round(max(0.0, x), 4), "y": round(max(0.0, y), 4),
            "w": round(min(1.0, face.width / W), 4), "h": round(min(1.0, face.height / H), 4), "opacity": 1}


def still_command(cmd: list[str], out_png: str) -> list[str]:
    """A clip command -> a command that writes ONE frame as RGB PNG (no video encoding)."""
    i = cmd.index("-filter_complex")
    graph = cmd[i + 1]
    if "format=yuv420p[vout]" not in graph:
        raise ThumbError("Unexpected render graph (no final format filter)", 500)
    cmd = cmd[:i + 1] + [graph.replace("format=yuv420p[vout]", "format=rgb24[vout]")] + cmd[i + 2:]
    j = cmd.index("[vout]")
    return cmd[:j + 1] + ["-frames:v", "1", "-update", "1", out_png]


def save_jpeg(png: Path, out: Path, max_bytes: int) -> dict:
    """JPG under max_bytes: quality 92, then lower in steps of 6 (and smaller, only if 40 is still too big)."""
    img = Image.open(png).convert("RGB")
    size = img.size
    while True:
        for q in range(92, 39, -6):
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=q, optimize=True, progressive=True)
            if buf.tell() <= max_bytes:
                out.write_bytes(buf.getvalue())
                return {"quality": q, "bytes": buf.tell(), "scaled": img.size != size}
        if img.width < 200:
            raise ThumbError(f"The JPG can not be made smaller than {max_bytes} bytes", 500)
        img = img.resize((int(img.width * 0.9), int(img.height * 0.9)), Image.LANCZOS)


def render(src: str, info: dict, spec: ThumbSpec, out_dir: Path, asset_path: Callable[[str], str],
           max_bytes: int) -> list[dict]:
    """Render every size of the spec -> [{name, width, height, bytes, …}] (PNG + JPG per size)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    t = min(spec.t, max(0.0, info["duration"] - 0.05))
    still = _still(src, t, out_dir / f"still_{t:.2f}.png")
    a = spec.adjust
    img = Image.open(still).convert("RGB")
    img = ImageEnhance.Brightness(img).enhance(a.brightness)
    img = ImageEnhance.Contrast(img).enhance(a.contrast)
    img = ImageEnhance.Color(img).enhance(a.saturation)
    files = []
    (ROOT / "storage" / "tmp").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="thumb_", dir=ROOT / "storage" / "tmp") as tmp:
        tmp = Path(tmp)
        base = tmp / "base.png"
        img.save(base)
        vinfo = VideoInfo(width=img.width, height=img.height, duration=1.0, has_audio=False, fps=25.0)
        for size, S in spec.sizes.items():
            fmt, quality, (W, H) = SIZES[size]
            paths = {}
            layers = [l.model_dump(by_alias=True) for l in S.layers]
            if S.face:
                face_png = tmp / f"face_{size}.png"
                layers.insert(0, face_box_png(img, S.face, W, H, face_png))
                paths[FACE_ASSET] = str(face_png)
            texts = [{**x.model_dump(by_alias=True), "from": None, "to": None, "anim_in": "none", "anim_out": "none"}
                     for x in S.texts]
            rs = RenderSpec.model_validate_json(json.dumps({
                "source_id": "0" * 32, "start": 0, "end": 0.1, "output": {"format": fmt, "quality": quality},
                "layout": {"id": "full", "slots": {"game": {"segments": [{"region": S.crop.model_dump()}]}}},
                "layers": layers, "texts": texts, "logo": S.logo.model_dump() if S.logo else None}))
            for aid in rs.asset_ids():
                if aid not in paths:
                    paths[aid] = asset_path(aid)
            opts = rs.to_options(paths.__getitem__)
            cmd, _dur = build_command(str(base), str(tmp / f"{size}.mp4"), opts, vinfo, work_dir=str(tmp), cwd=str(ROOT))
            png = out_dir / f"thumbnail_{size}.png"
            tmp_png = tmp / f"{size}.png"
            r = subprocess.run(still_command(cmd, str(tmp_png)), cwd=str(ROOT), capture_output=True, text=True,
                               timeout=120, creationflags=NO_WINDOW)
            if r.returncode != 0 or not tmp_png.exists():
                raise ThumbError(f"The thumbnail could not be made: {(r.stderr or '').strip()[-300:]}", 500)
            got = Image.open(tmp_png).size
            if got != (W, H):
                raise ThumbError(f"The thumbnail came out {got[0]}x{got[1]}, not {W}x{H}", 500)
            shutil.move(str(tmp_png), str(png))   # may be another drive (storage can be anywhere)
            jpg = out_dir / f"thumbnail_{size}.jpg"
            j = save_jpeg(png, jpg, max_bytes)
            files.append({"size": size, "width": W, "height": H, "png": png.name, "jpg": jpg.name,
                          "png_bytes": png.stat().st_size, "jpg_bytes": j["bytes"], "jpg_quality": j["quality"]})
    return files
