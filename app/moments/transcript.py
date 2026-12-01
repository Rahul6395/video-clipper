"""
Transcribe the WHOLE video once (with word timestamps) and cache it in
storage/sources/<id>/transcript.json. Every clip's captions can reuse it later.

A long video is done in 10-minute pieces (each piece's audio is cut with ffmpeg and given to the
normal captions provider), so memory stays small and progress is honest. Finished pieces are saved
in transcript.partial.json, so a stopped job continues where it was.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Callable, Optional

from ..captions.providers import TranscribeError, get_provider
from ..captions.transcribe import extract_wav

PIECE = 600.0       # seconds per piece
OVERLAP = 2.0       # each piece reads 2 s more, so a word on the border is complete
MODEL_ORDER = ["tiny", "base", "small", "medium"]


def _path(folder: Path) -> Path:
    return folder / "transcript.json"


def _atomic_write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def load(folder: Path) -> Optional[dict]:
    try:
        return json.loads(_path(folder).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def usable(cached: Optional[dict], language: str, model: str) -> bool:
    """Is a cached transcript good enough? Same language (or 'auto') and a model at least as big."""
    if not cached or not cached.get("complete"):
        return False
    lang_ok = language == "auto" or language in (cached.get("language"), cached.get("requested_language"))
    have = MODEL_ORDER.index(cached["model"]) if cached.get("model") in MODEL_ORDER else -1
    want = MODEL_ORDER.index(model) if model in MODEL_ORDER else 0
    return lang_ok and have >= want


def get(folder: Path, src: str, info: dict, language: str, model: str,
        on_progress: Optional[Callable[[float], None]] = None,
        on_message: Optional[Callable[[str], None]] = None) -> tuple[dict, bool]:
    """(transcript, came_from_cache). transcript = {language, model, words: [{text, start, end, prob}]}"""
    cached = load(folder)
    if usable(cached, language, model):
        return cached, True
    if not info.get("has_audio", True):
        raise TranscribeError("This video has no sound, so there is nothing to transcribe")

    duration = info["duration"]
    pieces = [(a, min(duration, a + PIECE)) for a in _frange(0.0, duration, PIECE)]
    part_file = folder / "transcript.partial.json"
    part = None
    try:
        part = json.loads(part_file.read_text(encoding="utf-8"))
        if part.get("model") != model or part.get("requested_language") != language:
            part = None
    except (OSError, ValueError):
        part = None
    part = part or {"model": model, "requested_language": language, "language": None, "done": 0, "words": []}

    provider = get_provider()
    for k in range(part["done"], len(pieces)):
        a, b = pieces[k]
        last = k == len(pieces) - 1

        def prog(f, k=k):
            if on_progress:
                on_progress(min(0.999, (k + f) / len(pieces)))

        def msg(m):
            if on_message and "Download" in m:   # only "downloading the model…" is worth showing
                on_message(m)

        with tempfile.TemporaryDirectory(prefix="moments_") as tmp:
            wav = str(Path(tmp) / "piece.wav")
            extract_wav(src, a, min(duration, b + (0 if last else OVERLAP)), wav)
            lang = part["language"] or language   # later pieces use the language found in the first one
            res = provider.transcribe(wav, lang, model, prog, msg)
        part["language"] = part["language"] or res["language"]
        last_end = part["words"][-1]["end"] if part["words"] else -1.0
        for w in res["words"]:
            s, e = round(w["start"] + a, 3), round(w["end"] + a, 3)
            if not last and s >= b:          # belongs to the next piece
                continue
            if s < last_end - 0.05:          # already have it from the piece before
                continue
            part["words"].append({**w, "start": s, "end": max(e, s + 0.01)})
        part["done"] = k + 1
        _atomic_write(part_file, part)
        prog(1.0)

    out = {"complete": True, "model": model, "requested_language": language,
           "language": part["language"] or (language if language != "auto" else "en"),
           "duration": duration, "words": part["words"]}
    _atomic_write(_path(folder), out)
    part_file.unlink(missing_ok=True)
    return out, False


def _frange(a: float, b: float, step: float):
    t = a
    while t < b - 0.05:
        yield t
        t += step


def words_in(transcript: Optional[dict], start: float, end: float) -> list[dict]:
    """Words that overlap start..end (source times)."""
    if not transcript:
        return []
    return [w for w in transcript["words"] if w["end"] > start and w["start"] < end]


def text_in(transcript: Optional[dict], start: float, end: float) -> str:
    return " ".join(w["text"] for w in words_in(transcript, start, end)).strip()
