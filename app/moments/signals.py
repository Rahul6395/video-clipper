"""
Sound + picture signals for the WHOLE video, one value every 0.5 s ("a bin").

ffmpeg only decodes; the maths is done here with numpy, so nothing depends on how a given ffmpeg
version prints filter results (works the same with FFmpeg 5.1 and 9.x):

  audio:   ffmpeg -> mono 8 kHz 16-bit PCM on stdout    -> rms_db, peak_db per bin
  picture: ffmpeg -> 2 frames/s, 64x36 grey, raw bytes   -> luma (black frames), motion, scene per bin

Both run at the same time (two ffmpeg processes). The result is cached in
storage/sources/<id>/signals.json and never computed twice.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from ..config import ffmpeg_threads

VERSION = 1
STEP = 0.5                    # seconds per bin
AUDIO_RATE = 8000             # enough for loudness, small
FRAME_W, FRAME_H = 64, 36     # tiny grey frames: enough for motion / cuts / black
SILENT_DB = -90.0             # what "no sound at all" is stored as


class SignalError(Exception):
    """Shown to the user as it is."""


def bins_for(duration: float) -> int:
    return max(1, int(np.ceil(duration / STEP)))


def _popen(args: list[str], err_file) -> subprocess.Popen:
    """Start ffmpeg with raw output on stdout. Arguments are a list (never a shell string)."""
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    return subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", *ffmpeg_threads(), *args],
                            stdout=subprocess.PIPE, stderr=err_file, creationflags=flags)


def _finish(proc: subprocess.Popen, err_file, what: str) -> None:
    proc.wait()
    if proc.returncode != 0:
        err_file.seek(0)
        msg = err_file.read().decode("utf-8", "replace").strip()[-300:]
        raise SignalError(f"Could not read the {what} of this video" + (f": {msg}" if msg else ""))


def read_audio(path: str, duration: float, on_progress: Callable[[float], None]) -> dict:
    """rms_db and peak_db (dBFS) for every 0.5 s."""
    n = bins_for(duration)
    per_bin = int(AUDIO_RATE * STEP)
    rms, peak = np.full(n, SILENT_DB, np.float32), np.full(n, SILENT_DB, np.float32)
    with tempfile.TemporaryFile() as err:
        proc = _popen(["-i", path, "-vn", "-ac", "1", "-ar", str(AUDIO_RATE), "-f", "s16le", "-acodec", "pcm_s16le", "-"], err)
        i, rest = 0, b""
        block = per_bin * 2 * 20            # read 10 s at a time
        while True:
            data = proc.stdout.read(block)
            if not data:
                break
            data = rest + data
            usable = len(data) // (per_bin * 2) * (per_bin * 2)
            rest = data[usable:]
            if usable:
                s = np.frombuffer(data[:usable], np.int16).astype(np.float32).reshape(-1, per_bin) / 32768.0
                k = min(len(s), n - i)
                if k > 0:
                    r = np.sqrt(np.mean(s[:k] ** 2, axis=1))
                    p = np.max(np.abs(s[:k]), axis=1)
                    rms[i:i + k] = 20 * np.log10(np.maximum(r, 1e-5))
                    peak[i:i + k] = 20 * np.log10(np.maximum(p, 1e-5))
                i += len(s)
                on_progress(min(1.0, i / n))
        if rest and i < n:                  # the last, shorter piece
            s = np.frombuffer(rest[: len(rest) // 2 * 2], np.int16).astype(np.float32) / 32768.0
            if len(s):
                rms[i] = 20 * np.log10(max(float(np.sqrt(np.mean(s ** 2))), 1e-5))
                peak[i] = 20 * np.log10(max(float(np.max(np.abs(s))), 1e-5))
        _finish(proc, err, "sound")
    return {"rms_db": rms, "peak_db": peak}


def read_picture(path: str, duration: float, on_progress: Callable[[float], None]) -> dict:
    """luma (0..1 brightness), motion (0..1 change from the frame before) and scene (0..1 histogram
    change, high at a cut) for every 0.5 s."""
    n = bins_for(duration)
    size = FRAME_W * FRAME_H
    luma, motion, scene = np.zeros(n, np.float32), np.zeros(n, np.float32), np.zeros(n, np.float32)
    with tempfile.TemporaryFile() as err:
        # fps=2 -> one frame per bin; the scale is tiny, so most of the time is decoding
        proc = _popen(["-i", path, "-an", "-sn", "-vf", f"fps={1 / STEP:g},scale={FRAME_W}:{FRAME_H},format=gray",
                       "-f", "rawvideo", "-pix_fmt", "gray", "-"], err)
        prev, prev_hist, i = None, None, 0
        while i < n:
            data = proc.stdout.read(size * 40)
            if not data:
                break
            while len(data) % size:         # make sure we have whole frames
                more = proc.stdout.read(size - len(data) % size)
                if not more:
                    data = data[: len(data) // size * size]
                    break
                data += more
            frames = np.frombuffer(data, np.uint8).reshape(-1, size).astype(np.float32)
            for f in frames:
                if i >= n:
                    break
                luma[i] = f.mean() / 255.0
                hist = np.bincount((f // 16).astype(np.int64), minlength=16) / size
                if prev is not None:
                    motion[i] = np.mean(np.abs(f - prev)) / 255.0
                    scene[i] = 0.5 * float(np.abs(hist - prev_hist).sum())
                prev, prev_hist = f, hist
                i += 1
            on_progress(min(1.0, i / n))
        proc.stdout.read()                  # let ffmpeg finish writing
        _finish(proc, err, "picture")
    if 0 < i < n:                           # a few missing frames at the very end: repeat the last one
        luma[i:] = luma[i - 1]
    return {"luma": luma, "motion": motion, "scene": scene}


def compute(path: str, duration: float, has_audio: bool, has_video: bool = True,
            on_progress: Optional[Callable[[float], None]] = None) -> dict:
    """All signals as numpy arrays (sound and picture are read at the same time)."""
    n = bins_for(duration)
    parts = {"audio": 0.0 if has_audio else 1.0, "video": 0.0 if has_video else 1.0}
    results: dict = {}
    errors: list[Exception] = []
    lock = threading.Lock()

    def report():
        if on_progress:
            on_progress(min(1.0, 0.5 * parts["audio"] + 0.5 * parts["video"]))

    def run(key, fn):
        def prog(f):
            with lock:
                parts[key] = f
                report()
        try:
            results.update(fn(path, duration, prog))
        except Exception as e:   # shown after both have stopped
            errors.append(e)

    threads = []
    if has_audio:
        threads.append(threading.Thread(target=run, args=("audio", read_audio), daemon=True))
    if has_video:
        threads.append(threading.Thread(target=run, args=("video", read_picture), daemon=True))
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        raise errors[0] if isinstance(errors[0], SignalError) else SignalError(str(errors[0]))
    results.setdefault("rms_db", np.full(n, SILENT_DB, np.float32))
    results.setdefault("peak_db", np.full(n, SILENT_DB, np.float32))
    for k in ("luma", "motion", "scene"):
        results.setdefault(k, np.zeros(n, np.float32) + (0.5 if k == "luma" else 0.0))
    return results


# ------------------------------------------------------------------ cache

KEYS = ("rms_db", "peak_db", "luma", "motion", "scene")


def cache_path(folder: Path) -> Path:
    return folder / "signals.json"


def load(folder: Path, duration: float) -> Optional[dict]:
    p = cache_path(folder)
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if d.get("version") != VERSION or abs(d.get("duration", -1) - duration) > 0.01:
        return None
    return {k: np.asarray(d[k], np.float32) for k in KEYS}


def save(folder: Path, duration: float, sig: dict) -> None:
    d = {"version": VERSION, "step": STEP, "duration": duration,
         **{k: [round(float(v), 4) for v in sig[k]] for k in KEYS}}
    tmp = cache_path(folder).with_suffix(".tmp")
    tmp.write_text(json.dumps(d, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, cache_path(folder))


def get(folder: Path, path: str, info: dict, on_progress: Optional[Callable[[float], None]] = None) -> tuple[dict, bool]:
    """(signals, came_from_cache). Computes and saves them the first time only."""
    cached = load(folder, info["duration"])
    if cached is not None:
        return cached, True
    sig = compute(path, info["duration"], info.get("has_audio", True), True, on_progress)
    save(folder, info["duration"], sig)
    return sig, False
