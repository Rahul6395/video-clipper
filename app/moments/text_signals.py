"""
Signals from the transcript, per 0.5 s bin: hype words, laughter, exclamations, speaking speed and
"someone is speaking". Also where sentences start and end (for clean cut points).

The word lists are in hype_words.json (English, Hinglish and Hindi), so they can be edited.
"""

from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

import numpy as np

from .signals import STEP, bins_for

WORDS_FILE = Path(__file__).with_name("hype_words.json")
SENTENCE_END = re.compile(r"[.?!।…]+[\"')\]]*$")   # "।" = Hindi full stop
SENTENCE_GAP = 0.7      # a pause this long also ends a sentence


def norm(text: str) -> str:
    """Lowercase, no punctuation (letters of every script, digits and emoji are kept)."""
    text = unicodedata.normalize("NFC", text.lower())
    keep = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat[0] in "LNM" or cat == "So" or ch in "'[]()":
            keep.append(ch)
        else:
            keep.append(" ")
    return " ".join("".join(keep).replace("'", "").split())


@lru_cache(maxsize=4)
def _lists(mtime: float) -> dict:
    d = json.loads(WORDS_FILE.read_text(encoding="utf-8"))
    hype = [norm(p) for key in ("en", "hinglish", "hindi") for p in d["hype"].get(key, [])]
    return {
        "hype": _by_first({tuple(p.split()) for p in hype if p}),
        "hype_w": float(d["hype"].get("weight", 1.0)),
        "laugh": {norm(w) for w in d["laughter"]["words"] if norm(w)},
        "laugh_w": float(d["laughter"].get("weight", 1.0)),
        "exclaim": {norm(w) for w in d["exclamations"]["words"] if norm(w)},
        "exclaim_w": float(d["exclamations"].get("weight", 1.0)),
    }


def _by_first(phrases: set) -> dict:
    """first word -> its phrases, longest first (fast lookup)."""
    out: dict = {}
    for p in sorted(phrases, key=len, reverse=True):
        out.setdefault(p[0], []).append(p)
    return out


def word_lists() -> dict:
    return _lists(WORDS_FILE.stat().st_mtime)   # re-read automatically when the file changes


def _bin(t: float, n: int) -> int:
    return min(n - 1, max(0, int(t / STEP)))


def find_hype(words: list[dict]) -> list[tuple[int, str]]:
    """(index of the first word, phrase) for every hype phrase. Longest phrases win."""
    L = word_lists()
    flat, owner = [], []          # one entry per token; owner = which word it came from
    for wi, w in enumerate(words):
        for t in norm(w["text"]).split():
            flat.append(t)
            owner.append(wi)
    hits, i = [], 0
    while i < len(flat):
        for phrase in L["hype"].get(flat[i], ()):
            k = len(phrase)
            if tuple(flat[i:i + k]) == phrase:
                hits.append((owner[i], " ".join(phrase)))
                i += k
                break
        else:
            i += 1
    return hits


def compute(words: list[dict], duration: float) -> dict:
    """numpy arrays (one value per bin): hype, laugh, exclaim, rate (words / s), speech (0..1)."""
    n = bins_for(duration)
    L = word_lists()
    hype, laugh, exclaim = np.zeros(n, np.float32), np.zeros(n, np.float32), np.zeros(n, np.float32)
    count, speech = np.zeros(n, np.float32), np.zeros(n, np.float32)
    for i, phrase in find_hype(words):
        hype[_bin(words[i]["start"], n)] += L["hype_w"]
    for w in words:
        b = _bin(w["start"], n)
        t = norm(w["text"])
        count[b] += 1
        if t in L["laugh"] or re.fullmatch(r"(ha){2,}h?|(he){2,}|(हा)+", t or "-"):
            laugh[b] += L["laugh_w"]
        if t in L["exclaim"] or w["text"].rstrip().endswith("!"):
            exclaim[b] += L["exclaim_w"]
        for k in range(_bin(w["start"], n), _bin(max(w["start"], w["end"] - 1e-3), n) + 1):
            speech[k] = 1.0
    win = max(1, int(round(2.0 / STEP)))       # speaking speed over 2 s
    rate = np.convolve(count, np.ones(win), "same") / (win * STEP)
    return {"hype": hype, "laugh": laugh, "exclaim": exclaim, "rate": rate.astype(np.float32), "speech": speech}


def sentences(words: list[dict]) -> tuple[list[float], list[float]]:
    """(sentence start times, sentence end times) from punctuation and pauses."""
    starts, ends = [], []
    for k, w in enumerate(words):
        prev = words[k - 1] if k else None
        if prev is None or SENTENCE_END.search(prev["text"]) or w["start"] - prev["end"] >= SENTENCE_GAP:
            starts.append(w["start"])
        nxt = words[k + 1] if k + 1 < len(words) else None
        if nxt is None or SENTENCE_END.search(w["text"]) or nxt["start"] - w["end"] >= SENTENCE_GAP:
            ends.append(w["end"])
    return starts, ends


def inside_word(words: list[dict], t: float, pad: float = 0.05) -> bool:
    """Is time t in the middle of a spoken word?"""
    import bisect
    starts = [w["start"] for w in words]
    i = bisect.bisect_right(starts, t) - 1
    return i >= 0 and words[i]["start"] + pad < t < words[i]["end"] - pad
