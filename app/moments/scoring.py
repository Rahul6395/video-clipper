"""
Find the best moments from the signals.

1. features():  every signal becomes 0..1 per 0.5 s bin (loud = louder than the last 60 s, ...).
2. per bin:     s = weighted mean of the features (weights per content type, weights.json).
3. windows:     a window of the target length slides over the video in 5 s steps. Its score:
                  base (average + the best 20 % of s)  + hook (strong first ~5 s)
                + peak position (the peak comes before ~70 % of the clip)
                then multiplied by the penalties: long silence, no speech (Smart), black frames,
                and (after snapping) starting / ending mid-sentence
4. best first:  snap start / end to a sentence edge or a quiet gap, keep the length in min..max,
                and keep only moments that do not overlap (at least 10 s apart).
"""

from __future__ import annotations

import bisect
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np

from .signals import STEP

WEIGHTS_FILE = Path(__file__).with_name("weights.json")
FEATURES = ("loud", "level", "peak", "scene", "motion", "hype", "laugh", "exclaim", "rate", "speech")
TEXT_FEATURES = {"hype", "laugh", "exclaim", "rate", "speech"}


def load_weights() -> dict:
    """weights.json, read every time (so a change works on the next run without a restart)."""
    return json.loads(WEIGHTS_FILE.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ features

def rolling_median(x: np.ndarray, win: int) -> np.ndarray:
    """Median of the `win` bins around each bin (edges padded)."""
    win = max(1, min(int(win), len(x)))
    if win <= 1:
        return x.copy()
    half = win // 2
    padded = np.pad(x, (half, win - 1 - half), mode="edge")
    view = np.lib.stride_tricks.sliding_window_view(padded, win)
    out = np.empty(len(x), np.float32)
    for a in range(0, len(x), 4096):        # in blocks: little memory even for a 10-hour video
        out[a:a + 4096] = np.median(view[a:a + 4096], axis=1)
    return out


def smooth(x: np.ndarray, seconds: float) -> np.ndarray:
    k = max(1, int(round(seconds / STEP)))
    return np.convolve(x, np.ones(k) / k, "same").astype(np.float32)


def quiet_threshold(rms_db: np.ndarray) -> float:
    """dBFS below which a bin counts as quiet: a bit above the video's own noise floor,
    but never above -35 dB (constant music is not 'silence') and never below -50 dB."""
    floor = float(np.percentile(rms_db, 10))
    return max(-50.0, min(-35.0, floor + 6.0))


def features(sig: dict, text: Optional[dict]) -> dict:
    """All features as 0..1 arrays + helpers (quiet, black, dead)."""
    rms, peak = sig["rms_db"], sig["peak_db"]
    n = len(rms)
    win60 = int(60 / STEP)
    lo, hi = float(np.percentile(rms, 10)), float(np.percentile(rms, 98))
    f = {
        "loud": np.clip((rms - rolling_median(rms, win60)) / 12.0, 0, 1),
        "level": np.clip((rms - lo) / max(hi - lo, 6.0), 0, 1),
        "peak": np.clip((peak - rolling_median(peak, win60)) / 12.0, 0, 1),
        "scene": np.clip(sig["scene"] / 0.35, 0, 1),
        "motion": np.clip(sig["motion"] / max(float(np.percentile(sig["motion"], 95)), 0.01), 0, 1) * 0.8,
    }
    if text:
        f["hype"] = np.clip(np.convolve(text["hype"], np.ones(4), "same"), 0, 1)
        f["laugh"] = np.clip(np.convolve(text["laugh"], np.ones(4), "same"), 0, 1)
        f["exclaim"] = np.clip(np.convolve(text["exclaim"], np.ones(4), "same") / 2.0, 0, 1)
        f["rate"] = np.clip((text["rate"] - 2.0) / 2.5, 0, 1)
        f["speech"] = smooth(text["speech"], 2.0)
    else:
        for k in TEXT_FEATURES:
            f[k] = np.zeros(n, np.float32)
    f = {k: v.astype(np.float32) for k, v in f.items()}
    quiet = rms < quiet_threshold(rms)
    f["_quiet"] = quiet                                  # silence
    f["_black"] = (sig["luma"] < 0.06) & (sig["motion"] < 0.01)
    f["_nospeech"] = (text["speech"] < 0.5) if text else np.zeros(n, bool)
    return f


def long_runs(mask: np.ndarray, min_bins: int) -> np.ndarray:
    """True where `mask` is True for at least min_bins bins in a row."""
    out = np.zeros(len(mask), bool)
    i, n = 0, len(mask)
    while i < n:
        if mask[i]:
            j = i
            while j < n and mask[j]:
                j += 1
            if j - i >= min_bins:
                out[i:j] = True
            i = j
        else:
            i += 1
    return out


def runs(mask: np.ndarray) -> list[tuple[float, float]]:
    """(start, end) seconds of every run of True bins (end is just inside the last bin)."""
    out, i, n = [], 0, len(mask)
    while i < n:
        if mask[i]:
            j = i
            while j < n and mask[j]:
                j += 1
            out.append((i * STEP, j * STEP - 0.05))
            i = j
        else:
            i += 1
    return out


def bin_score(f: dict, content_type: str, W: dict, smart: bool) -> np.ndarray:
    """s per bin (0..1): weighted mean of the features for this content type."""
    weights = W["content_types"].get(content_type, W["content_types"]["other"])
    used = {k: float(weights.get(k, 0)) for k in FEATURES if smart or k not in TEXT_FEATURES}
    total = sum(used.values()) or 1.0
    s = sum(w * f[k] for k, w in used.items()) / total
    return np.clip(s, 0, 1).astype(np.float32)


# ------------------------------------------------------------------ windows

@dataclass
class Ctx:
    """Everything a window score needs."""
    f: dict
    s: np.ndarray
    s_s: np.ndarray            # s smoothed over 2 s (peaks, hook, the graph)
    dead_long: np.ndarray      # bins in a long silence
    nospeech_long: np.ndarray  # bins in a long part without speech (Smart)
    W: dict
    duration: float
    min_len: float
    max_len: float
    words: list = field(default_factory=list)
    word_starts: list = field(default_factory=list)
    sent_starts: list = field(default_factory=list)
    sent_ends: list = field(default_factory=list)
    quiet_runs: list = field(default_factory=list)
    smart: bool = False


def window_parts(c: Ctx, a: float, b: float) -> dict:
    """The parts of a window's score (all roughly 0..1) + its raw score."""
    i, j = int(a / STEP), max(int(a / STEP) + 1, int(np.ceil(b / STEP)))
    j = min(j, len(c.s))
    seg, seg_s = c.s[i:j], c.s_s[i:j]
    L = max(1, len(seg))
    k = max(1, L // 5)
    base = 0.5 * float(seg.mean()) + 0.5 * float(np.sort(seg)[-k:].mean())
    hook_bins = max(1, int(c.W["window"]["hook_seconds"] / STEP))
    hook = float(seg_s[:hook_bins].max())
    p = int(np.argmax(seg_s))
    rel = p / L
    pb = c.W["window"]["peak_before"]
    peak_term = 1.0 if rel <= pb else max(0.0, 1.0 - (rel - pb) / max(1e-6, 1.0 - pb))
    strength = float(seg_s.max())
    dead = float(c.dead_long[i:j].mean())
    nospeech = float(c.nospeech_long[i:j].mean())
    black = float(c.f["_black"][i:j].mean())
    w, pen = c.W["window"], c.W["penalties"]
    # good parts add up; penalties multiply (a window that is 80 % silent keeps only part of its score)
    good = w["base"] * base + w["hook"] * hook + w["peak_position"] * peak_term * strength
    raw = (good * (1 - min(0.95, pen["silence"] * dead)) * (1 - min(0.95, pen.get("no_speech", 0) * nospeech))
           * (1 - min(0.95, pen["black"] * black)))
    return {"base": base, "hook": hook, "peak_rel": rel, "peak_t": a + (p + 0.5) * STEP, "strength": strength,
            "dead": dead, "no_speech": nospeech, "black": black, "raw": raw}


# ------------------------------------------------------------------ cut points

def _in_word(c: Ctx, t: float) -> bool:
    i = bisect.bisect_right(c.word_starts, t) - 1
    return i >= 0 and c.words[i]["start"] + 0.05 < t < c.words[i]["end"] - 0.05


def _in_sentence(c: Ctx, t: float) -> bool:
    """Is time t inside a sentence (not in the pause between two sentences)?"""
    i = bisect.bisect_right(c.sent_starts, t + 0.2) - 1
    return 0 <= i < len(c.sent_ends) and c.sent_starts[i] + 0.2 < t < c.sent_ends[i] - 0.1


def snap_start(c: Ctx, t: float, lo: float, hi: float) -> tuple[float, Optional[str]]:
    """Move a start to a sentence start (Smart) or into a quiet gap, within lo..hi."""
    S = c.W["snap"]
    a, b = max(lo, t - S["start_before_seconds"]), min(hi, t + S["start_after_seconds"])
    best = None
    for s0 in c.sent_starts[bisect.bisect_left(c.sent_starts, a + 0.15):]:
        p = s0 - 0.15
        if p > b:
            break
        cost = abs(p - t) - 1.5                           # sentence starts are preferred
        if best is None or cost < best[0]:
            best = (cost, p, "sentence")
    for r0, r1 in c.quiet_runs:
        if r1 < a or r0 > b:
            continue
        p = min(max(t, r0, a), r1, b)
        if c.smart and _in_word(c, p):
            continue
        cost = abs(p - t)
        if best is None or cost < best[0]:
            best = (cost, p, "silence")
    return (round(best[1], 2), best[2]) if best else (round(min(max(t, lo), hi), 2), None)


def snap_end(c: Ctx, t: float, start: float, limit: float) -> tuple[float, Optional[str]]:
    """Move an end to a sentence end (Smart) or into a quiet gap, keeping min_len..max_len."""
    lo, hi = start + c.min_len, min(start + c.max_len, limit)
    E = c.W["snap"]["end_seconds"]
    a, b = max(lo, t - E), min(hi, t + E)
    if a > b:
        a, b = lo, hi
    best = None
    for e0 in c.sent_ends[bisect.bisect_left(c.sent_ends, a - 0.25):]:
        p = min(e0 + 0.25, c.duration)
        if p > b:
            break
        if p < a:
            continue
        cost = abs(p - t) - 1.5
        if best is None or cost < best[0]:
            best = (cost, p, "sentence")
    for r0, r1 in c.quiet_runs:
        if r1 < a or r0 > b:
            continue
        p = min(max(t, r0, a), r1, b)
        if c.smart and _in_word(c, p):
            continue
        cost = abs(p - t)
        if best is None or cost < best[0]:
            best = (cost, p, "silence")
    if best:
        return round(best[1], 2), best[2]
    return round(min(max(t, lo), hi), 2), None


# ------------------------------------------------------------------ choosing

def _conflict(a: float, b: float, zones: list[tuple[float, float]], gap: float) -> bool:
    return any(a < z1 + gap and b > z0 - gap for z0, z1 in zones)


def make_ctx(sig: dict, text: Optional[dict], words: list, sentences: tuple, duration: float,
             content_type: str, min_len: float, max_len: float, smart: bool) -> Ctx:
    W = load_weights()
    f = features(sig, text if smart else None)
    s = bin_score(f, content_type, W, smart)
    run_bins = int(W["penalties"]["silence_run_seconds"] / STEP)
    dead_long = long_runs(f["_quiet"], run_bins)
    nospeech_long = long_runs(f["_nospeech"], run_bins * 2)
    starts, ends = sentences if smart else ([], [])
    return Ctx(f=f, s=s, s_s=smooth(s, 2.0), dead_long=dead_long, nospeech_long=nospeech_long, W=W, duration=duration,
               min_len=min_len, max_len=max_len, words=words if smart else [],
               word_starts=[w["start"] for w in words] if smart else [],
               sent_starts=starts, sent_ends=ends, quiet_runs=runs(f["_quiet"]), smart=smart)


def signal_values(c: Ctx, a: float, b: float) -> dict:
    """Average of every feature over a window (saved with each moment and in feedback.jsonl)."""
    i, j = int(a / STEP), min(len(c.s), max(int(a / STEP) + 1, int(np.ceil(b / STEP))))
    out = {k: round(float(c.f[k][i:j].mean()), 4) for k in FEATURES}
    out.update({f"{k}_max": round(float(c.f[k][i:j].max()), 4) for k in ("loud", "peak", "hype", "laugh")})
    return out


def score_window(c: Ctx, a: float, b: float, snapped: Optional[dict] = None) -> dict:
    """Parts + raw score of one (already cut) window, with the mid-sentence penalty."""
    parts = window_parts(c, a, b)
    mid = int(_in_sentence(c, a)) + int(_in_sentence(c, b)) if c.smart else 0
    parts["mid_sentence"] = mid
    parts["raw"] *= max(0.0, 1 - c.W["penalties"]["mid_sentence"] * mid)
    return parts


def candidates(c: Ctx, range_start: float, range_end: float, want: int,
               exclude: list[tuple[float, float]] = ()) -> list[dict]:
    """The best `want` moments in range_start..range_end that do not touch `exclude`."""
    W = c.W["window"]
    target = (c.min_len + c.max_len) / 2
    step, gap = W["step_seconds"], W["min_gap_seconds"]
    range_end = min(range_end, c.duration)
    if range_end - range_start < c.min_len - 0.01:
        return []
    starts = np.arange(range_start, max(range_start, range_end - target) + 1e-6, step)
    if not len(starts):
        starts = np.array([range_start])
    pre = []
    for a in starts:
        b = min(a + target, range_end)
        pre.append((window_parts(c, float(a), float(b))["raw"], float(a), float(b)))
    pre.sort(key=lambda x: -x[0])

    chosen: list[dict] = []
    zones = list(exclude)
    for _raw, a0, b0 in pre:
        if len(chosen) >= want:
            break
        if _conflict(a0, b0, zones, gap):
            continue
        a, ks = snap_start(c, a0, range_start, max(range_start, range_end - c.min_len))
        b, ke = snap_end(c, b0 + (a - a0), a, range_end)
        if b - a < c.min_len - 0.01:          # near the end of the range: move the start back
            a = max(range_start, round(b - c.min_len, 2))
        if b - a < c.min_len - 0.01 or b - a > c.max_len + 0.01 or _conflict(a, b, zones, gap):
            continue
        snapped = {"start": ks, "end": ke}
        parts = score_window(c, a, b, snapped)
        chosen.append({"start": a, "end": b, "snapped": snapped, "parts": parts, "signals": signal_values(c, a, b)})
        zones.append((a, b))
    return chosen


def reference_raw(c: Ctx) -> float:
    """The best raw score of any window in the video. Signal score = 100 * raw / this."""
    target = (c.min_len + c.max_len) / 2
    best = 0.0
    for a in np.arange(0, max(0.0, c.duration - target) + 1e-6, c.W["window"]["step_seconds"]):
        best = max(best, window_parts(c, float(a), float(min(a + target, c.duration)))["raw"])
    return best if best > 1e-6 else 1.0


def signal_score(raw: float, ref: float) -> int:
    return int(round(max(0.0, min(100.0, 100.0 * raw / ref))))


def curve(c: Ctx, max_points: int = 1500) -> dict:
    """The hype graph: s smoothed, 0..100, at most max_points values (max of each group)."""
    s = smooth(c.s, 5.0)
    top = float(s.max()) or 1.0
    k = max(1, int(np.ceil(len(s) / max_points)))
    pad = (-len(s)) % k
    v = np.pad(s, (0, pad)).reshape(-1, k).max(axis=1)
    return {"step": STEP * k, "values": [int(round(100 * x / top)) for x in v]}


# ------------------------------------------------------------------ words for people

LABELS = {"loud": ("Gets much louder", "Loud moment"), "level": ("One of the loudest parts", "Loud moment"),
          "peak": ("Sudden loud sound", "Big reaction"), "scene": ("Fast cuts", "Fast cuts"),
          "motion": ("Lots of action on screen", "Action"), "hype": ("Hype words", "Hype"),
          "laugh": ("Laughter", "Funny moment"), "exclaim": ("Exclamations", "Big reaction"),
          "rate": ("Fast talking", "Heated talk"), "speech": ("Lots of talking", "Talk")}


def describe(c: Ctx, m: dict, content_type: str, hype_phrases: list[str]) -> tuple[str, str]:
    """(title, reason) without AI, from the strongest signals."""
    weights = c.W["content_types"].get(content_type, c.W["content_types"]["other"])
    sv = m["signals"]
    contrib = sorted(((weights.get(k, 0) * max(sv[k], sv.get(f"{k}_max", 0) * 0.7), k) for k in FEATURES
                      if c.smart or k not in TEXT_FEATURES), reverse=True)
    top = [k for v, k in contrib[:2] if v > 0.02] or ["level"]
    bits = []
    for k in top:
        if k == "hype" and hype_phrases:
            bits.append("Hype words: " + ", ".join(f"“{p}”" for p in hype_phrases[:3]))
        else:
            bits.append(LABELS[k][0])
    p = m["parts"]
    if p["hook"] > 0.5:
        bits.append("strong start")
    if p["peak_rel"] <= c.W["window"]["peak_before"]:
        bits.append(f"peak at {int(p['peak_rel'] * 100)}%")
    mins, secs = divmod(int(p["peak_t"]), 60)
    title = f"{LABELS[top[0]][1]} at {mins}:{secs:02d}"
    reason = "; ".join(bits[:1]) + (" · " + ", ".join(bits[1:]) if len(bits) > 1 else "")
    return title, reason[0].upper() + reason[1:]
