"""
AI ranking (Smart mode): send ONLY the timestamped transcript of the candidates to the AI,
get back JSON (score, title, hook line, reason, better start / end, hashtags), check it with
Pydantic and cache it. Any problem (error, timeout, bad JSON) -> that batch keeps the signal
score, and a note says so in the UI.
"""

from __future__ import annotations

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from typing import Optional

from pydantic import ValidationError

from .base import AIAnswer, LLMError, Provider

_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="llm")

SYSTEM = """You are an expert short-form video editor (TikTok, Instagram Reels, YouTube Shorts).
You get parts of a long {content_type} video as transcript lines with timestamps (seconds in the long video).
For EACH candidate decide how good it is as a stand-alone {min_len:g}-{max_len:g} second clip:
a strong hook in the first seconds, a clear payoff, emotion / humour / surprise, and it makes sense without context.

Answer with JSON only, no other text, in exactly this shape:
{{"moments": [{{"id": "<candidate id>", "score": <0-100>, "title": "<short catchy title, max 60 characters>",
  "hook": "<one line of text to show at the top of the video, max 80 characters>",
  "reason": "<one short line: why this works or not>",
  "start": <better start in seconds>, "end": <better end in seconds>,
  "hashtags": ["#tag1", "#tag2", "#tag3"]}}]}}

Rules: one entry for every candidate id. start/end may move at most {max_shift:g} seconds from the given
times and the length must stay between {min_len:g} and {max_len:g} seconds. Start at the beginning of a
sentence and end after a sentence ends. 3-5 hashtags. Write title, hook and reason in the video's language
({language}); Hinglish is fine for Hindi videos."""


def _fmt(t: float) -> str:
    m, s = divmod(max(0.0, t), 60)
    return f"{int(m)}:{s:04.1f}"


def transcript_lines(words: list[dict], start: float, end: float, pad: float = 10.0) -> str:
    """'[12.3] text' lines, a new line at every pause or every ~6 s, from start-pad to end+pad."""
    lines, cur, t0, last = [], [], None, None
    for w in words:
        if w["end"] <= start - pad or w["start"] >= end + pad:
            continue
        if cur and (w["start"] - last > 0.7 or w["start"] - t0 > 6):
            lines.append(f"[{t0:.1f}] " + " ".join(cur))
            cur = []
        if not cur:
            t0 = w["start"]
        cur.append(w["text"])
        last = w["end"]
    if cur:
        lines.append(f"[{t0:.1f}] " + " ".join(cur))
    return "\n".join(lines) or "(no speech)"


def build_user(cands: list[dict], words: list[dict]) -> str:
    parts = []
    for c in cands:
        parts.append(f"### Candidate id={c['id']}  start={c['start']:.1f}  end={c['end']:.1f}  "
                     f"({_fmt(c['start'])} - {_fmt(c['end'])})\n{transcript_lines(words, c['start'], c['end'])}")
    return "\n\n".join(parts)


def parse_answer(text: str) -> AIAnswer:
    """The model's text -> AIAnswer. Accepts ```json fences and text around the JSON."""
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    a, b = t.find("{"), t.rfind("}")
    if a < 0 or b <= a:
        raise LLMError("The AI answer was not JSON")
    try:
        data = json.loads(t[a:b + 1])
    except ValueError as e:
        raise LLMError(f"The AI answer was not valid JSON ({e.msg})")
    if isinstance(data, list):
        data = {"moments": data}
    try:
        return AIAnswer.model_validate(data)
    except ValidationError as e:
        raise LLMError(f"The AI answer had the wrong fields ({e.error_count()} problems)")


def call(provider: Provider, system: str, user: str, timeout: float) -> str:
    """provider.complete() with a hard time limit (some network stacks ignore their own timeout)."""
    fut = _pool.submit(provider.complete, system, user, timeout)
    try:
        return fut.result(timeout=timeout + 2)
    except FutureTimeout:
        raise LLMError(f"The AI did not answer within {timeout:g} s")


def rank(cands: list[dict], words: list[dict], provider: Provider, cache_dir: Path, *,
         content_type: str, language: str, min_len: float, max_len: float, duration: float,
         max_shift: float = 10, batch_size: int = 10, timeout: float = 60,
         on_progress=None) -> tuple[dict, Optional[str]]:
    """-> ({candidate id: checked AI result dict}, note or None). Missing ids = use the signal score."""
    system = SYSTEM.format(content_type=content_type, min_len=min_len, max_len=max_len,
                           max_shift=max_shift, language=language or "auto")
    out, problems = {}, []
    batches = [cands[i:i + batch_size] for i in range(0, len(cands), batch_size)]
    cache_dir.mkdir(parents=True, exist_ok=True)
    for k, batch in enumerate(batches):
        user = build_user(batch, words)
        key = hashlib.sha256(json.dumps([provider.name, provider.model, system, user]).encode()).hexdigest()[:32]
        cfile = cache_dir / f"{key}.json"
        try:
            if cfile.exists():
                answer = AIAnswer.model_validate_json(cfile.read_text(encoding="utf-8"))
            else:
                answer = parse_answer(call(provider, system, user, timeout))
                cfile.write_text(answer.model_dump_json(), encoding="utf-8")
        except (LLMError, ValidationError, OSError) as e:
            problems.append(str(e) if isinstance(e, LLMError) else "bad cached answer")
            continue
        finally:
            if on_progress:
                on_progress((k + 1) / len(batches))
        by_id = {c["id"]: c for c in batch}
        for m in answer.moments:
            c = by_id.get(m.id)
            if not c:
                continue
            start, end = m.start, m.end
            ok = (abs(start - c["start"]) <= max_shift + 0.01 and abs(end - c["end"]) <= max_shift + 0.01
                  and min_len - 0.01 <= end - start <= max_len + 0.01 and 0 <= start and end <= duration + 0.01)
            if not ok:                     # keep our own (snapped) times
                start, end = c["start"], c["end"]
            out[c["id"]] = {"score": round(m.score), "title": m.title.strip(), "hook": m.hook.strip(),
                            "reason": m.reason.strip(), "start": round(start, 2), "end": round(end, 2),
                            "hashtags": m.hashtags, "moved": (start, end) != (c["start"], c["end"])}
    missing = len(cands) - len(out)
    note = None
    if problems or missing:
        why = problems[0] if problems else "the AI skipped some moments"
        note = (f"AI ranking failed ({why}) – using the signal score" if not out
                else f"AI ranking worked for {len(out)} of {len(cands)} moments ({why}); the rest use the signal score")
    return out, note
