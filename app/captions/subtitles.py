"""
.srt and .vtt subtitle files (not burned in) – for uploading to YouTube etc.

chunks = [{"start": 12.3, "end": 13.1, "lines": [[{"text": "Hello", ...}, ...], ...]}]  (SOURCE seconds)
Times in the file are clip times (t - clip_start). Chunks outside the clip are left out.
"""

from __future__ import annotations


def _ts(sec: float, sep: str) -> str:
    ms = int(round(max(0.0, sec) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def _cues(chunks: list[dict], clip_start: float, clip_end: float):
    dur = clip_end - clip_start
    for c in chunks:
        a, b = c["start"] - clip_start, c["end"] - clip_start
        if b <= 0 or a >= dur:
            continue
        lines = [" ".join(w["text"] for w in line).strip() for line in c["lines"]]
        lines = [l for l in lines if l]
        if lines:
            yield max(0.0, a), min(dur, b), lines


def to_srt(chunks: list[dict], clip_start: float, clip_end: float) -> str:
    out = []
    for n, (a, b, lines) in enumerate(_cues(chunks, clip_start, clip_end), 1):
        out.append(f"{n}\n{_ts(a, ',')} --> {_ts(b, ',')}\n" + "\n".join(lines) + "\n")
    return "\n".join(out)


def to_vtt(chunks: list[dict], clip_start: float, clip_end: float) -> str:
    out = ["WEBVTT", ""]
    for a, b, lines in _cues(chunks, clip_start, clip_end):
        # "-->" must not appear inside a cue's text in WebVTT
        out.append(f"{_ts(a, '.')} --> {_ts(b, '.')}\n" + "\n".join(l.replace("-->", "→") for l in lines) + "\n")
    return "\n".join(out)
