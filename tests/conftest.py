"""
Shared test assets, made once per test run with ffmpeg / Pillow:
  - landscape.mp4 : 10 s, 1920x1080 testsrc2 + sine audio, with a PURE WHITE box
                    (the fake watermark) at WATERMARK = (x, y, w, h)
  - portrait.mp4  : 10 s, 720x1280, with audio
  - overlay.png   : 200x200 transparent PNG with an opaque red circle in the middle
"""

from __future__ import annotations

import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Tests use their own storage folder (sources, assets, jobs), never the real one.
# Must be set before app.config is imported.
TEST_STORAGE = Path(tempfile.mkdtemp(prefix="clipper_test_storage_"))
os.environ["CLIPPER_STORAGE"] = str(TEST_STORAGE)
os.environ["CLIPPER_NO_DOTENV"] = "1"   # never read the developer's .env (API keys) in tests
os.environ["LLM_PROVIDER"] = "none"     # no real AI calls in tests
atexit.register(shutil.rmtree, TEST_STORAGE, True)   # delete it when the tests finish
os.environ.setdefault("CLIPPER_CHUNK_MB", "1")   # small chunks -> many chunks even with small test files

# fake watermark in the 1920x1080 test video (pixels)
WATERMARK = (1600, 60, 240, 100)
# the hide area we draw over it, as fractions of the source frame (a bit bigger than the watermark)
WATERMARK_HIDE = {"x": 1580 / 1920, "y": 40 / 1080, "w": 280 / 1920, "h": 140 / 1080}


def ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def ffprobe_json(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json",
                          "-show_streams", "-show_format", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def video_size_and_duration(path: Path) -> tuple[int, int, float]:
    data = ffprobe_json(path)
    v = next(s for s in data["streams"] if s["codec_type"] == "video")
    return int(v["width"]), int(v["height"]), float(data["format"]["duration"])


def grab_frame(path: Path, t: float, out_png: Path):
    """Return one frame of a video as a Pillow RGB image."""
    from PIL import Image
    ffmpeg("-ss", f"{t:.3f}", "-i", str(path), "-frames:v", "1", str(out_png))
    return Image.open(out_png).convert("RGB")


@pytest.fixture(scope="session")
def assets(tmp_path_factory) -> dict[str, Path]:
    d = tmp_path_factory.mktemp("assets")
    wx, wy, ww, wh = WATERMARK

    landscape = d / "landscape.mp4"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30:d=10",
           "-f", "lavfi", "-i", "sine=frequency=440:duration=10",
           "-vf", f"drawbox=x={wx}:y={wy}:w={ww}:h={wh}:color=white:t=fill",
           "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-shortest", str(landscape))

    portrait = d / "portrait.mp4"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=720x1280:r=30:d=10",
           "-f", "lavfi", "-i", "sine=frequency=660:duration=10",
           "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-shortest", str(portrait))

    from PIL import Image, ImageDraw
    png = d / "overlay.png"
    im = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    ImageDraw.Draw(im).ellipse((20, 20, 180, 180), fill=(255, 0, 0, 255))
    im.save(png)

    return {"landscape": landscape, "portrait": portrait, "png": png, "dir": d}
