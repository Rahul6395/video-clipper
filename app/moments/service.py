"""
Auto Clips: analyse a long video, suggest the best moments, keep the user's decisions.

    storage/sources/<id>/signals.json     sound + picture signals (cached, never computed twice)
    storage/sources/<id>/transcript.json  the whole video's words (Smart mode, cached)
    storage/sources/<id>/llm_cache/       AI answers (cached)
    storage/sources/<id>/moments.json     settings, suggested moments, decisions, the hype graph
    storage/feedback.jsonl                one line per accept / reject, with the signal values

analyze() runs inside a job (see jobs.submit_task) and reports progress + the stage name.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Annotated, Literal, Optional

from pydantic import Field, model_validator

from ..render.spec import Strict
from . import llm, scoring, signals, text_signals, transcript
from .llm.rank import rank

Lang = Annotated[str, Field(pattern=r"^(auto|[a-z]{2,3})$")]
Secs = Annotated[float, Field(ge=0, le=1e6)]
LEN_MIN, LEN_MAX = 15, 90


class MomentsError(Exception):
    """Shown to the user (400 unless status says otherwise)."""

    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


# ------------------------------------------------------------------ request models (Pydantic)

class Settings(Strict):
    min_len: Annotated[float, Field(ge=LEN_MIN, le=LEN_MAX)] = 50
    max_len: Annotated[float, Field(ge=LEN_MIN, le=LEN_MAX)] = 60
    count: Literal[5, 10, 20] = 10
    mode: Literal["fast", "smart"] = "fast"
    content_type: Literal["gaming", "podcast", "vlog", "sports", "other"] = "gaming"
    language: Lang = "auto"
    model: Optional[Literal["tiny", "base", "small", "medium"]] = None   # None = small on a GPU, base on the CPU
    use_ai: bool = True                     # Smart mode: ask the AI provider (if one is set)
    range_start: Optional[Secs] = None      # search only this part of the video
    range_end: Optional[Secs] = None

    @model_validator(mode="after")
    def _check(self):
        if self.min_len > self.max_len:
            raise ValueError("min_len must not be more than max_len")
        if self.range_start is not None and self.range_end is not None and self.range_end <= self.range_start:
            raise ValueError("range_end must be after range_start")
        return self


class Patch(Strict):
    status: Optional[Literal["accepted", "rejected", "pending"]] = None
    start: Optional[Secs] = None
    end: Optional[Secs] = None

    @model_validator(mode="after")
    def _check(self):
        if self.status is None and self.start is None and self.end is None:
            raise ValueError("send at least one of: status, start, end")
        return self


class AddMoment(Strict):
    start: Secs
    end: Secs


class More(Strict):
    count: Optional[Literal[5, 10, 20]] = None


# ------------------------------------------------------------------ helpers

def whisper_device() -> str:
    try:
        import ctranslate2
        return "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
    except Exception:
        return "cpu"


def transcription_available() -> bool:
    try:
        import faster_whisper  # noqa: F401
        return True
    except Exception:
        return False


def _now() -> float:
    return round(time.time(), 3)


def _atomic(path: Path, data: dict) -> None:
    tmp = path.with_name(f"{path.stem}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    for attempt in range(20):        # Windows: antivirus / indexer can hold the file for a moment
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.025)


class MomentStore:
    """moments.json per source + the shared feedback log."""

    def __init__(self, feedback_file: Path):
        self.feedback_file = feedback_file
        self._locks: dict[str, threading.RLock] = {}
        self._guard = threading.Lock()
        self.running: dict[str, str] = {}   # source id -> id of its running analysis job

    def lock(self, sid: str) -> threading.RLock:
        with self._guard:
            return self._locks.setdefault(sid, threading.RLock())

    @staticmethod
    def path(folder: Path) -> Path:
        return folder / "moments.json"

    def load(self, folder: Path) -> Optional[dict]:
        try:
            return json.loads(self.path(folder).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def save(self, folder: Path, doc: dict) -> None:
        doc["updated"] = _now()
        _atomic(self.path(folder), doc)

    def log(self, entry: dict) -> None:
        self.feedback_file.parent.mkdir(parents=True, exist_ok=True)
        with self._guard, open(self.feedback_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def public(doc: Optional[dict], job_id: Optional[str] = None) -> dict:
    """What GET /moments returns."""
    if not doc:
        return {"moments": [], "settings": None, "curve": None, "note": None, "job": job_id}
    keys = ("settings", "curve", "note", "mode_used", "language", "duration", "updated", "ai")
    return {**{k: doc.get(k) for k in keys}, "moments": doc.get("moments", []), "job": job_id}


# ------------------------------------------------------------------ analysis

class Run:
    """One analysis (or 'find more'): loads the cached signals / transcript and scores."""

    def __init__(self, folder: Path, src: str, info: dict, settings: Settings, job=None):
        self.folder, self.src, self.info, self.st, self.job = folder, src, info, settings, job
        self.duration = float(info["duration"])
        self.notes: list[str] = []

    # progress: a job shows "progress" (0..1) and "message" (the stage)
    def stage(self, msg: str, progress: Optional[float] = None) -> None:
        if self.job is not None:
            self.job.message = msg
            if progress is not None:
                self.job.progress = max(self.job.progress, min(0.99, progress))

    def range(self) -> tuple[float, float]:
        a = min(self.st.range_start or 0.0, self.duration)
        b = min(self.st.range_end if self.st.range_end is not None else self.duration, self.duration)
        if b - a < self.st.min_len - 0.01:
            where = "selected range" if self.st.range_start is not None or self.st.range_end is not None else "video"
            raise MomentsError(f"The {where} ({b - a:.1f} s) is shorter than the minimum clip length ({self.st.min_len:g} s)")
        return a, b

    def load_inputs(self, p0: float, p1: float) -> tuple[dict, Optional[dict]]:
        """(signals, transcript or None). Progress goes from p0 to p1."""
        smart = self.st.mode == "smart"
        sig_end = p0 + (p1 - p0) * (0.3 if smart else 1.0)
        self.stage("Reading audio", p0)

        def sp(f):
            self.stage(f"Reading audio + picture {int(f * 100)}%", p0 + (sig_end - p0) * f)
        try:
            sig, cached = signals.get(self.folder, self.src, self.info, sp)
        except signals.SignalError as e:
            raise MomentsError(str(e))
        if cached:
            self.stage("Reading audio (cached)", sig_end)
        tr = None
        if smart:
            if not self.info.get("has_audio", True):
                self.notes.append("This video has no sound, so Smart mode worked like Fast mode")
            elif not transcription_available():
                self.notes.append("Transcription is not installed (faster-whisper), so Smart mode worked like Fast mode")
            else:
                model = self.st.model or ("small" if whisper_device() == "cuda" else "base")
                self.stage("Transcribing 0%", sig_end)

                def tp(f):
                    self.stage(f"Transcribing {int(f * 100)}%", sig_end + (p1 - sig_end) * f)
                from ..captions.providers import TranscribeError
                try:
                    tr, _cached = transcript.get(self.folder, self.src, self.info, self.st.language, model, tp,
                                                 lambda m: self.stage(m))
                except TranscribeError as e:
                    self.notes.append(f"Transcription failed ({e}), so Smart mode worked like Fast mode")
        self.stage("Finding loud moments", p1)
        return sig, tr

    def context(self, sig: dict, tr: Optional[dict]) -> scoring.Ctx:
        smart = tr is not None
        words = tr["words"] if tr else []
        text = text_signals.compute(words, self.duration) if smart else None
        sents = text_signals.sentences(words) if smart else ([], [])
        return scoring.make_ctx(sig, text, words, sents, self.duration, self.st.content_type,
                                self.st.min_len, self.st.max_len, smart)

    def find(self, exclude: list[tuple[float, float]], run_no: int, ref_raw: Optional[float] = None,
             p0: float = 0.0) -> tuple[list[dict], dict]:
        """The new moments + extra info for moments.json."""
        sig, tr = self.load_inputs(p0, p0 + (0.85 - p0) * 0.95)
        c = self.context(sig, tr)
        a, b = self.range()
        self.stage("Finding the best moments", 0.86)
        provider = None
        if c.smart and self.st.use_ai:
            try:
                provider = llm.get_provider()
                if provider.name == "none":
                    provider = None
            except llm.LLMError as e:
                self.notes.append(f"AI ranking is off: {e}")
        W = c.W
        n = self.st.count
        want = n * int(W["ai"]["candidates_per_clip"]) if provider else n
        found = scoring.candidates(c, a, b, want, exclude)
        ref = ref_raw or scoring.reference_raw(c)
        for m in found:
            m["id"] = uuid.uuid4().hex[:12]
            m["signal_score"] = scoring.signal_score(m["parts"]["raw"], ref)
        # nothing happens in these: not worth suggesting
        found = [m for m in found if m["signal_score"] >= W["window"].get("min_score", 0)]

        ai_results: dict = {}
        ai_state = "off"
        if provider and found:
            self.stage("AI ranking", 0.9)
            ai_results, note = rank(
                found, tr["words"], provider, self.folder / "llm_cache", content_type=self.st.content_type,
                language=(tr or {}).get("language") or self.st.language, min_len=self.st.min_len,
                max_len=self.st.max_len, duration=self.duration, max_shift=float(W["ai"]["max_shift_seconds"]),
                batch_size=int(W["ai"]["batch_size"]),
                timeout=float(os.environ.get("LLM_TIMEOUT", W["ai"]["timeout_seconds"])),
                on_progress=lambda f: self.stage(f"AI ranking {int(f * 100)}%", 0.9 + 0.08 * f))
            ai_state = "ok" if not note else ("fallback" if not ai_results else "partial")
            if note:
                self.notes.append(note)

        mix = W["mix"]
        total_w = (mix["signal"] + mix["ai"]) or 1.0
        moments, zones = [], list(exclude)
        for m in found:
            ai = ai_results.get(m["id"])
            if ai:
                score = round((mix["signal"] * m["signal_score"] + mix["ai"] * ai["score"]) / total_w)
            else:
                score = m["signal_score"]
            m["score"] = int(score)
            m["ai_result"] = ai
        found.sort(key=lambda m: -m["score"])
        for m in found:
            if len(moments) >= n:
                break
            ai = m.pop("ai_result")
            start, end = m["start"], m["end"]
            if ai and ai["moved"] and not scoring._conflict(ai["start"], ai["end"], zones, 0.0):
                start, end = ai["start"], ai["end"]
            zones.append((start, end))
            words = text_signals.find_hype(transcript.words_in(tr, start, end)) if tr else []
            title, reason = scoring.describe(c, m, self.st.content_type, [p for _i, p in words])
            moments.append({
                "id": m["id"], "start": start, "end": end, "orig_start": m["start"], "orig_end": m["end"],
                "status": "pending", "source": "auto", "run": run_no,
                "score": m["score"], "signal_score": m["signal_score"], "ai_score": ai["score"] if ai else None,
                "title": (ai or {}).get("title") or title, "hook": (ai or {}).get("hook", ""),
                "reason": (ai or {}).get("reason") or reason, "signal_reason": reason,
                "hashtags": (ai or {}).get("hashtags", []),
                "ai": "ok" if ai else ("fallback" if provider else "off"),
                "peak_t": round(min(max(m["parts"]["peak_t"], start), end), 2),
                "snapped": m["snapped"], "signals": m["signals"],
                "parts": {k: round(float(v), 4) for k, v in m["parts"].items()},
                "text": transcript.text_in(tr, start, end) if tr else "",
                "created": _now(), "decided": None,
            })
        moments.sort(key=lambda m: m["start"])
        extra = {"ref_raw": ref, "curve": scoring.curve(c), "mode_used": "smart" if c.smart else "fast",
                 "language": (tr or {}).get("language"), "ai": ai_state}
        return moments, extra


def analyze(store: MomentStore, folder: Path, src: str, info: dict, settings: Settings, job=None) -> dict:
    """A new 'Find best moments' run. Keeps accepted + manual moments from before (and avoids them)."""
    run = Run(folder, src, info, settings, job)
    run.range()                                   # check early
    with store.lock(folder.name):
        old = store.load(folder) or {}
    keep = [m for m in old.get("moments", []) if m["status"] == "accepted" or m.get("source") == "manual"]
    run_no = int(old.get("runs", 0)) + 1
    moments, extra = run.find([(m["start"], m["end"]) for m in keep], run_no)
    with store.lock(folder.name):
        doc = {"version": 1, "source_id": folder.name, "duration": run.duration,
               "settings": settings.model_dump(), "runs": run_no, **extra,
               "note": " · ".join(run.notes) or None,
               "moments": sorted(keep + moments, key=lambda m: m["start"])}
        store.save(folder, doc)
    run.stage("Done", 1.0)
    return {"found": len(moments), "note": doc["note"]}


def find_more(store: MomentStore, folder: Path, src: str, info: dict, count: Optional[int], job=None) -> dict:
    """The next best moments: skips every existing moment (so also the rejected areas)."""
    with store.lock(folder.name):
        doc = store.load(folder)
    if not doc or not doc.get("settings"):
        raise MomentsError("Run 'Find best moments' first")
    st = Settings.model_validate({**doc["settings"], **({"count": count} if count else {})})
    run = Run(folder, src, info, st, job)
    run_no = int(doc.get("runs", 1)) + 1
    exclude = [(m["start"], m["end"]) for m in doc["moments"]]
    moments, extra = run.find(exclude, run_no, ref_raw=doc.get("ref_raw"))
    with store.lock(folder.name):
        doc = store.load(folder) or doc          # decisions may have changed while we worked
        doc["moments"] = sorted(doc["moments"] + moments, key=lambda m: m["start"])
        doc["runs"] = run_no
        doc["note"] = " · ".join(run.notes) or (None if moments else "No more moments found that do not overlap")
        store.save(folder, doc)
    run.stage("Done", 1.0)
    return {"found": len(moments), "note": doc["note"]}


def _length_error(st: dict, a: float, b: float) -> Optional[str]:
    L = b - a
    if L < st["min_len"] - 0.05 or L > st["max_len"] + 0.05:
        return f"The clip must be {st['min_len']:g}–{st['max_len']:g} s long (this one is {L:.1f} s)"
    return None


def add_manual(store: MomentStore, folder: Path, src: str, info: dict, body: AddMoment) -> dict:
    duration = float(info["duration"])
    a, b = round(body.start, 2), round(min(body.end, duration), 2)
    if b <= a:
        raise MomentsError("end must be after start")
    with store.lock(folder.name):
        doc = store.load(folder) or {"version": 1, "source_id": folder.name, "duration": duration,
                                     "settings": Settings().model_dump(), "runs": 0, "moments": [],
                                     "curve": None, "note": None}
        err = _length_error(doc["settings"], a, b)
        if err:
            raise MomentsError(err)
        m = {"id": uuid.uuid4().hex[:12], "start": a, "end": b, "orig_start": a, "orig_end": b,
             "status": "pending", "source": "manual", "run": doc.get("runs", 0), "score": None,
             "signal_score": None, "ai_score": None, "title": f"Manual clip at {int(a) // 60}:{int(a) % 60:02d}",
             "hook": "", "reason": "Added by hand", "signal_reason": "", "hashtags": [], "ai": "off",
             "peak_t": round((a + b) / 2, 2), "snapped": {"start": None, "end": None}, "signals": None,
             "parts": None, "text": transcript.text_in(transcript.load(folder), a, b),
             "created": _now(), "decided": None}
        sig = signals.load(folder, duration)
        if sig is not None and doc.get("ref_raw"):   # score it like the others (all from the cache)
            st = Settings.model_validate(doc["settings"])
            tr = transcript.load(folder) if doc.get("mode_used") == "smart" else None
            c = Run(folder, src, info, st).context(sig, tr)
            parts = scoring.score_window(c, a, b)
            m.update(signal_score=scoring.signal_score(parts["raw"], doc["ref_raw"]), signals=scoring.signal_values(c, a, b),
                     parts={k: round(float(v), 4) for k, v in parts.items()})
            m["score"] = m["signal_score"]
        doc["moments"] = sorted(doc["moments"] + [m], key=lambda x: x["start"])
        store.save(folder, doc)
    return m


def patch(store: MomentStore, folder: Path, info: dict, mid: str, body: Patch) -> dict:
    duration = float(info["duration"])
    with store.lock(folder.name):
        doc = store.load(folder)
        if not doc:
            raise MomentsError("No moments for this video yet", 404)
        m = next((x for x in doc["moments"] if x["id"] == mid), None)
        if not m:
            raise MomentsError("Moment not found", 404)
        a = round(body.start, 2) if body.start is not None else m["start"]
        b = round(body.end, 2) if body.end is not None else m["end"]
        if b <= a:
            raise MomentsError("end must be after start")
        if b > duration + 0.05:
            raise MomentsError(f"end ({b:.1f} s) is after the end of the video ({duration:.1f} s)")
        if (a, b) != (m["start"], m["end"]):
            err = _length_error(doc["settings"], a, b)
            if err:
                raise MomentsError(err)
            m["start"], m["end"] = a, b
            m["peak_t"] = round(min(max(m["peak_t"], a), b), 2)
            tr = transcript.load(folder)
            if tr:
                m["text"] = transcript.text_in(tr, a, b)
        old_status = m["status"]
        if body.status and body.status != old_status:
            m["status"] = body.status
            m["decided"] = _now() if body.status != "pending" else None
            store.log({"time": _now(), "source_id": folder.name, "moment_id": mid, "from": old_status,
                       "to": body.status, "start": m["start"], "end": m["end"], "score": m["score"],
                       "signal_score": m["signal_score"], "ai_score": m["ai_score"], "source": m.get("source"),
                       "content_type": doc["settings"].get("content_type"), "mode": doc.get("mode_used"),
                       "signals": m.get("signals"), "parts": m.get("parts")})
        store.save(folder, doc)
    return m
