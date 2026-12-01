"""
The channel profile (saved once, in storage/profile.json) and the credit fields of a source video.

The credit line is made from a template, e.g. "🎥 Credit: {streamer} – {source_link}". Only the
placeholders {streamer} and {source_link} are allowed; their values come from the source video
(PATCH /api/sources/{id}).
"""

from __future__ import annotations

import json
import os
import re
import string
import threading
from pathlib import Path
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

PLACEHOLDERS = {"streamer", "source_link"}
_lock = threading.Lock()

Short = Annotated[str, Field(max_length=200)]


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    channel_name: Annotated[str, Field(max_length=80)] = ""
    niche: Annotated[str, Field(max_length=120)] = ""            # e.g. "gaming stream clips"
    language: Literal["en", "hi", "hinglish", "same"] = "same"   # same = the language of the clip
    tone: Literal["hype", "funny", "serious"] = "hype"
    cta: Annotated[str, Field(max_length=150)] = "Follow for daily clips"
    credit_template: Short = "🎥 Credit: {streamer} – {source_link}"
    always_hashtags: Annotated[list[Annotated[str, Field(max_length=60)]], Field(max_length=10)] = []
    banned_words: Annotated[list[Annotated[str, Field(max_length=60)]], Field(max_length=200)] = []

    @field_validator("credit_template")
    @classmethod
    def _placeholders(cls, v: str) -> str:
        try:
            names = {f for _t, f, _s, _c in string.Formatter().parse(v) if f is not None}
        except ValueError:
            raise ValueError("the credit template has a { without a } (use {streamer} and {source_link})")
        bad = names - PLACEHOLDERS
        if bad:
            raise ValueError(f"unknown placeholder {{{sorted(bad)[0]}}} in the credit template "
                             "(use {streamer} and {source_link})")
        return v

    @field_validator("always_hashtags", "banned_words")
    @classmethod
    def _clean_list(cls, v: list[str]) -> list[str]:
        return [x.strip() for x in v if x and x.strip()]


class SourceCredit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    streamer: Annotated[str, Field(max_length=80)] = ""
    source_link: Annotated[str, Field(max_length=300)] = ""

    @field_validator("source_link")
    @classmethod
    def _link(cls, v: str) -> str:
        if v and not re.match(r"^https?://[^\s/$.?#][^\s]*$", v, re.IGNORECASE):
            raise ValueError("source_link must be a web address starting with http:// or https://")
        return v


def load(path: Path) -> Profile:
    try:
        return Profile.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return Profile()


def save(path: Path, p: Profile) -> Profile:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with _lock:
        tmp.write_text(p.model_dump_json(indent=1), encoding="utf-8")
        os.replace(tmp, path)
    return p


def credit_line(p: Profile, credit: Optional[dict]) -> str:
    """The credit line, or "" when the template needs a value the source does not have."""
    if not p.credit_template.strip():
        return ""
    values = {k: (credit or {}).get(k, "").strip() for k in PLACEHOLDERS}
    needed = {f for _t, f, _s, _c in string.Formatter().parse(p.credit_template) if f}
    if any(not values[k] for k in needed):
        return ""
    return p.credit_template.format(**values).strip()
