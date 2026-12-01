"""
Publish Kit glue for the API: find a clip by its id, build the AI's input, run / store kits.

A clip's id is its moment's id (12 hex characters, see app/moments). The server finds the source
video through the moments.json files (and remembers it).
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..moments import transcript as transcript_mod
from . import kit as kit_mod
from .kit import KitError, KitStore
from .profile import Profile

CLIP_ID = re.compile(r"[0-9a-f]{12}")


class Word(BaseModel):
    model_config = ConfigDict(extra="ignore")
    text: Annotated[str, Field(max_length=100)]
    start: Annotated[float, Field(ge=0)]
    end: Annotated[float, Field(ge=0)]


class ClipInput(BaseModel):
    """What the browser may send about a clip: its current times, and caption words when there is
    no cached transcript (a Fast-mode clip that got captions)."""
    model_config = ConfigDict(extra="forbid")
    start: Optional[Annotated[float, Field(ge=0)]] = None
    end: Optional[Annotated[float, Field(ge=0)]] = None
    words: Optional[Annotated[list[Word], Field(max_length=3000)]] = None

    @model_validator(mode="after")
    def _times(self):
        if (self.start is None) != (self.end is None):
            raise ValueError("send both start and end, or neither")
        if self.start is not None and self.end - self.start < 1:
            raise ValueError("end must be at least 1 s after start")
        return self


class GenerateRequest(ClipInput):
    regenerate: bool = False      # "Regenerate all": new suggestions, locked fields stay


class RegenerateRequest(ClipInput):
    field: Literal["hook", "title", "description", "hashtags", "tags", "thumbnail_text"]


class BatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    clip_ids: Annotated[list[Annotated[str, Field(pattern=r"^[0-9a-f]{12}$")]], Field(min_length=1, max_length=50)]
    regenerate: bool = False
    clips: dict[str, ClipInput] = {}     # clip id -> current times / words (optional)


class Clips:
    """clip id -> (source id, moment), found through storage/sources/*/moments.json."""

    def __init__(self, sources_root: Path):
        self.root = sources_root
        self._where: dict[str, str] = {}
        self._lock = threading.Lock()

    def _moment(self, sid: str, clip_id: str) -> Optional[dict]:
        try:
            doc = json.loads((self.root / sid / "moments.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return next((m for m in doc.get("moments", []) if m.get("id") == clip_id), None)

    def find(self, clip_id: str) -> tuple[str, dict]:
        if not CLIP_ID.fullmatch(clip_id or ""):
            raise KitError("Clip not found", 404)
        with self._lock:
            sid = self._where.get(clip_id)
        if sid:
            m = self._moment(sid, clip_id)
            if m:
                return sid, m
        for f in self.root.glob("*/moments.json"):
            m = self._moment(f.parent.name, clip_id)
            if m:
                with self._lock:
                    self._where[clip_id] = f.parent.name
                return f.parent.name, m
        raise KitError("Clip not found (accept a moment first; the video may have expired)", 404)


def context(sid: str, folder: Path, moment: dict, info: dict, given: Optional[ClipInput]) -> dict:
    """The AI's input for one clip: times, transcript words (cached transcript, else the browser's
    caption words), the moment's reason and score."""
    start, end = moment["start"], moment["end"]
    if given and given.start is not None:
        start, end = given.start, given.end
    dur = info.get("duration") or end
    if start >= dur:
        raise KitError(f"start ({start}s) is after the end of the video ({dur:.1f}s)")
    end = min(end, dur)
    whole = transcript_mod.load(folder)
    language = None
    if whole and whole.get("complete"):
        words, language = transcript_mod.words_in(whole, start, end), whole.get("language")
    elif given and given.words:
        words = [w.model_dump() for w in given.words if w.end > start and w.start < end]
    else:
        words = []
    reason = " · ".join(x for x in (moment.get("reason"), moment.get("signal_reason")) if x)
    return {"clip_id": moment["id"], "source_id": sid, "start": start, "end": end, "words": words,
            "language": language, "reason": reason, "score": moment.get("score"), "title": moment.get("title")}


def credit_of(meta: dict) -> dict:
    return {"streamer": meta.get("streamer", ""), "source_link": meta.get("source_link", "")}


def make_kit(store: KitStore, folder: Path, ctx: dict, p: Profile, credit: dict, regenerate: bool) -> dict:
    with store.lock(ctx["clip_id"]):
        old = store.load(folder, ctx["clip_id"])
        if old and not regenerate:
            return old
        kit = kit_mod.generate(ctx, p, credit, old, folder / "llm_cache", regenerate=regenerate)
        return store.save(folder, kit)


def redo_field(store: KitStore, folder: Path, ctx: dict, p: Profile, credit: dict, field: str) -> dict:
    with store.lock(ctx["clip_id"]):
        kit = store.load(folder, ctx["clip_id"])
        if not kit:
            raise KitError("Make the publish kit first", 404)
        kit = kit_mod.regenerate_field(kit, field, ctx, p, credit, folder / "llm_cache")
        return store.save(folder, kit)
