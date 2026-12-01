"""
Fake stream recordings with a small webcam on the left middle, like a real one:

  red_cam_video   : 1920x1080 testsrc2 + audio, a SOLID RED 428x260 box at (4, 520). No face, so the
                    detector can't find it: tests pass this box in as if it had been detected.
  astro_cam_video : the same 428x260 box at (4, 520) with a 4 px white border (webcam frames have
                    one; the detector snaps to it), red inside, and the astronaut photo (240x240)
                    in the middle as the streamer's face. The detector finds it (IoU ~0.95).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CAM = (4, 520, 428, 260)                                       # source pixels
CAM_BOX = {"x": 4 / 1920, "y": 520 / 1080, "w": 428 / 1920, "h": 260 / 1080}
# the red part of the astro webcam, left of the photo (inside the border): x 10-96, y 530-770
RED_PART = (10, 530, 86, 240)


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def red_cam_video(out: Path, seconds: int = 10) -> Path:
    x, y, w, h = CAM
    _ffmpeg("-f", "lavfi", "-i", f"testsrc2=s=1920x1080:r=30:d={seconds}",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
            "-vf", f"drawbox=x={x}:y={y}:w={w}:h={h}:color=red:t=fill",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(out))
    return out


def astro_cam_video(out: Path, seconds: int = 6) -> Path:
    x, y, w, h = CAM
    _ffmpeg("-f", "lavfi", "-i", f"testsrc2=s=1920x1080:r=30:d={seconds}",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
            "-loop", "1", "-i", str(ROOT / "tests/fixtures/astronaut.png"),
            "-filter_complex",
            f"color=red:s={w}x{h}:r=30,drawbox=x=0:y=0:w=iw:h=ih:color=white:t=4[box];"
            f"[2:v]scale=240:240[face];[box][face]overlay=(W-w)/2:(H-h)/2:shortest=1[cam];"
            f"[0:v][cam]overlay={x}:{y}:shortest=1,format=yuv420p[v]",
            "-map", "[v]", "-map", "1:a", "-t", str(seconds),
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-c:a", "aac", str(out))
    return out


def iou(a: dict, b: dict) -> float:
    ix = max(0.0, min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"]))
    iy = max(0.0, min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"]))
    inter = ix * iy
    return inter / (a["w"] * a["h"] + b["w"] * b["h"] - inter)
