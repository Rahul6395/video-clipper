"""
Transcribe ONE clip of a source: cut its audio (+0.5 s on both sides) to a 16 kHz mono WAV with
ffmpeg, give it to the provider, and turn the times back into SOURCE-video seconds.

Results are cached in storage/captions/<source id>/<start>_<end>_<model>_<language>.json, so asking
again (or after a page reload) is instant.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Callable, Optional

from .providers import TranscribeError, get_provider

PAD = 0.5   # seconds of extra audio before and after the clip (so the first / last word is complete)


def extract_wav(src: str, start: float, end: float, out: str) -> None:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.3f}",
                        "-t", f"{end - start:.3f}", "-i", src, "-vn", "-ac", "1", "-ar", "16000",
                        "-c:a", "pcm_s16le", out], capture_output=True, text=True, timeout=600)
    if r.returncode != 0 or not Path(out).exists():
        raise TranscribeError("Could not read the audio of this video" + (f": {r.stderr.strip()[-200:]}" if r.stderr else ""))


def cache_file(cache_dir: Path, start: float, end: float, model: str, language: str) -> Path:
    return cache_dir / f"{start:.2f}_{end:.2f}_{model}_{language}.json"


def transcribe_clip(src: str, duration: float, has_audio: bool, start: float, end: float,
                    language: str, model: str, cache_dir: Path,
                    on_progress: Optional[Callable[[float], None]] = None,
                    on_message: Optional[Callable[[str], None]] = None) -> dict:
    """-> {language, model, start, end, words: [{text, start, end, prob}]} with SOURCE-video times."""
    if not has_audio:
        raise TranscribeError("This video has no sound, so there is nothing to transcribe")
    cached = cache_file(cache_dir, start, end, model, language)
    if cached.exists():
        return json.loads(cached.read_text(encoding="utf-8"))

    a, b = max(0.0, start - PAD), min(duration, end + PAD)
    with tempfile.TemporaryDirectory(prefix="captions_") as tmp:
        wav = str(Path(tmp) / "clip.wav")
        if on_message:
            on_message("Reading the audio…")
        extract_wav(src, a, b, wav)
        res = get_provider().transcribe(wav, language, model, on_progress, on_message)

    words = []
    for w in res["words"]:
        s, e = round(w["start"] + a, 3), round(w["end"] + a, 3)
        if e >= start - PAD and s <= end + PAD:
            words.append({**w, "start": s, "end": max(e, s + 0.01)})
    out = {"language": res["language"], "model": model, "start": start, "end": end, "words": words}
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out
