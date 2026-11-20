"""
Facecam detection: find the streamer's webcam box in a gameplay video.

    detect_facecam(video_path, start, end) -> {"found": bool, "box": {x, y, w, h} (fractions), "confidence": 0-1}

How:
  1. take ~12 frames spread over the clip (ffmpeg, small size)
  2. find faces with OpenCV YuNet (model downloaded to models/ the first time);
     if that is not possible, use the Haar cascade that ships with OpenCV
  3. a face that stays in about the same place in most frames = the facecam
     (a face that moves around is probably a game character)
  4. grow the face box ~3x (a webcam shows head + shoulders)
  5. snap the box edges to strong straight lines nearby (webcam overlays usually have a border):
     Canny + HoughLinesP on the MEDIAN of the frames, so moving game pixels fade away
  6. keep it inside the frame
"""

from __future__ import annotations

import os
import subprocess
import urllib.request
from pathlib import Path
from typing import Optional

os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")   # hide OpenCV's harmless backend warnings

import cv2  # noqa: E402
import numpy as np  # noqa: E402

try:   # OpenCV 5 logs a harmless "Targets are not supported" warning for every frame
    cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
except AttributeError:
    pass

from ..config import ROOT  # noqa: E402

MODEL_URL = ("https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/"
             "face_detection_yunet_2023mar.onnx")
MODEL_PATH = ROOT / "models" / "face_detection_yunet_2023mar.onnx"
SAMPLES = 12
WORK_WIDTH = 960          # frames are analysed at this width (fast, still enough detail)


class DetectError(Exception):
    pass


# ------------------------------------------------------------------ frames

def sample_frames(path: str, start: float, end: float, n: int = SAMPLES, width: int = WORK_WIDTH) -> list[np.ndarray]:
    """n frames (BGR numpy arrays) spread evenly over start..end."""
    frames = []
    span = max(0.1, end - start)
    for i in range(n):
        t = start + span * (i + 0.5) / n
        out = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", path,
                              "-frames:v", "1", "-vf", f"scale={width}:-2", "-f", "image2pipe", "-vcodec", "png", "-"],
                             capture_output=True, timeout=60)
        if out.returncode == 0 and out.stdout:
            img = cv2.imdecode(np.frombuffer(out.stdout, np.uint8), cv2.IMREAD_COLOR)
            if img is not None:
                frames.append(img)
    if not frames:
        raise DetectError("Could not read frames from the video")
    return frames


# ------------------------------------------------------------------ face detectors

def _yunet_model() -> Optional[Path]:
    """The YuNet model file, downloaded once. None if that is not possible (offline)."""
    if MODEL_PATH.exists() and MODEL_PATH.stat().st_size > 100_000:
        return MODEL_PATH
    try:
        MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = MODEL_PATH.with_suffix(".part")
        req = urllib.request.Request(MODEL_URL, headers={"User-Agent": "video-clipper"})
        with urllib.request.urlopen(req, timeout=30) as r:
            tmp.write_bytes(r.read())
        tmp.replace(MODEL_PATH)
        return MODEL_PATH
    except Exception:
        return None


def find_faces(img: np.ndarray, use_yunet: bool = True) -> list[tuple[float, float, float, float, float]]:
    """Faces in one frame: [(x, y, w, h, score)] in pixels."""
    h, w = img.shape[:2]
    model = _yunet_model() if use_yunet else None
    if model:
        det = cv2.FaceDetectorYN.create(str(model), "", (w, h), 0.6, 0.3, 50)
        _, faces = det.detect(img)
        if faces is None:
            return []
        return [(float(f[0]), float(f[1]), float(f[2]), float(f[3]), float(f[14])) for f in faces]
    # fallback: Haar cascade (ships with OpenCV 4, less accurate; OpenCV 5 dropped it)
    if not hasattr(cv2, "CascadeClassifier"):
        raise DetectError("The face detection model could not be downloaded (no internet?). Try again later.")
    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    found = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=6, minSize=(w // 30, w // 30))
    return [(float(x), float(y), float(fw), float(fh), 0.7) for x, y, fw, fh in found]


# ------------------------------------------------------------------ the facecam

def _iou(a, b) -> float:
    ax, ay, aw, ah = a[:4]
    bx, by, bw, bh = b[:4]
    ix = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    return inter / (aw * ah + bw * bh - inter + 1e-9)


def stable_face(faces_per_frame: list[list[tuple]]) -> Optional[tuple[list[float], float]]:
    """
    The face that is in about the same place in most frames.
    Returns (median box [x, y, w, h], share of frames it was found in) or None.
    """
    groups: list[list[tuple]] = []
    for faces in faces_per_frame:
        for f in faces:
            for gr in groups:
                if _iou(gr[0], f) > 0.4:     # same place as the group's first face
                    gr.append(f)
                    break
            else:
                groups.append([f])
    n = len(faces_per_frame)
    best = None
    for gr in groups:
        share = len({id(x) for x in gr}) / n
        if share < 0.5:
            continue
        key = (share, np.median([f[2] * f[3] for f in gr]))
        if best is None or key > best[0]:
            best = (key, gr)
    if not best:
        return None
    gr = best[1]
    box = [float(np.median([f[i] for f in gr])) for i in range(4)]
    return box, min(1.0, len(gr) / n)


def snap_to_lines(box: list[float], face: list[float], ref: np.ndarray, reach: float = 5.0) -> list[float]:
    """
    Move each edge of box (x, y, w, h) to the webcam's border line, if there is one.

    For every side we look OUTWARD from the face for a long straight line that runs past the face
    (a webcam border), up to `reach` face-sizes away, and take the one closest to the guessed edge.
    Lines are found on `ref` (the median frame), where only things that don't move stay sharp.
    """
    H, W = ref.shape[:2]
    fx, fy, fw, fh = face
    fcx, fcy = fx + fw / 2, fy + fh / 2
    x0, y0, bw, bh = box
    x1, y1 = x0 + bw, y0 + bh
    gray = cv2.cvtColor(ref, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 60, 160)
    lines = cv2.HoughLinesP(edges, 1, np.pi / 180, threshold=40,
                            minLineLength=int(1.2 * min(fw, fh)), maxLineGap=6)
    horiz, vert = [], []
    if lines is not None:
        for lx0, ly0, lx1, ly1 in np.asarray(lines).reshape(-1, 4):   # OpenCV 4: (N,1,4), OpenCV 5: (N,4)
            if abs(int(ly1) - int(ly0)) <= 2:
                horiz.append(((ly0 + ly1) / 2, min(lx0, lx1), max(lx0, lx1)))   # y, x range
            elif abs(int(lx1) - int(lx0)) <= 2:
                vert.append(((lx0 + lx1) / 2, min(ly0, ly1), max(ly0, ly1)))    # x, y range

    def pick(guess, cands, outside, across, min_len):
        # outside(pos): is the line on the outer side of the face, not too far away?
        # across: the face centre on the other axis – a border line must run past it
        # min_len: a border is long. Of the lines that qualify we take the LONGEST: a webcam border
        # runs along the whole cam, lines inside the picture (a collar, flag stripes) are shorter.
        best = None   # (length, -distance, position)
        for pos, a, b in cands:
            if outside(pos) and a <= across <= b and b - a >= min_len:
                key = (round(float(b - a) / 4), -abs(pos - guess), pos)   # lengths within 4 px count as equal
                if best is None or key > best:
                    best = key
        return guess if best is None else best[2]

    nx0 = pick(x0, vert, lambda p: fx - reach * fw <= p < fx, fcy, 2 * fh)
    nx1 = pick(x1, vert, lambda p: fx + fw < p <= fx + fw + reach * fw, fcy, 2 * fh)
    ny0 = pick(y0, horiz, lambda p: fy - reach * fh <= p < fy, fcx, 2 * fw)
    ny1 = pick(y1, horiz, lambda p: fy + fh < p <= fy + fh + reach * fh, fcx, 2 * fw)
    # an edge close to the frame border goes all the way (webcams usually sit in a corner)
    if nx0 < 0.02 * W:
        nx0 = 0
    if ny0 < 0.02 * H:
        ny0 = 0
    if nx1 > 0.98 * W:
        nx1 = W
    if ny1 > 0.98 * H:
        ny1 = H
    return [nx0, ny0, nx1 - nx0, ny1 - ny0]


def detect_facecam(path: str, start: float, end: float, use_yunet: bool = True) -> dict:
    frames = sample_frames(path, start, end)
    H, W = frames[0].shape[:2]
    found = stable_face([find_faces(f, use_yunet) for f in frames])
    if not found:
        return {"found": False, "box": None, "confidence": 0.0}
    (fx, fy, fw, fh), share = found
    # webcam = about 3x the face, a little lower than the face centre (shoulders)
    cx, cy = fx + fw / 2, fy + fh / 2 + 0.25 * fh
    bw, bh = 3 * fw, 3 * fh
    box = [cx - bw / 2, cy - bh / 2, bw, bh]
    box = [max(0.0, box[0]), max(0.0, box[1]), box[2], box[3]]
    box[2], box[3] = min(box[2], W - box[0]), min(box[3], H - box[1])
    median = np.median(np.stack(frames), axis=0).astype(np.uint8)
    box = snap_to_lines(box, [fx, fy, fw, fh], median)
    x, y, w, h = box
    x, y = max(0.0, x), max(0.0, y)
    w, h = min(w, W - x), min(h, H - y)
    return {"found": True, "confidence": round(float(share), 2),
            "box": {"x": round(float(x / W), 4), "y": round(float(y / H), 4),
                    "w": round(float(w / W), 4), "h": round(float(h / H), 4)}}
