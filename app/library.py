"""
Library files the app ships with: fonts and emoji.

The browser only ever sends an ID (e.g. font "anton", emoji "1f525"). The server looks the id
up in the manifest and finds the file itself – it never accepts a file path from a client.

    static/fonts/fonts.json   made by tools/make_fonts.py
    static/emoji/emoji.json   made by tools/make_emoji.py
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .config import ROOT

FONTS_JSON = ROOT / "static" / "fonts" / "fonts.json"
EMOJI_JSON = ROOT / "static" / "emoji" / "emoji.json"


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


_fonts = _load(FONTS_JSON)
FONTS: dict[str, dict] = {f["id"]: f for f in _fonts.get("fonts", [])}
DEFAULT_FONT: str = _fonts.get("default", next(iter(FONTS), ""))
FONTS_DIR: str = _fonts.get("fontsdir", "static/fonts/ttf")    # relative to the project root (for libass)

_emoji = _load(EMOJI_JSON)
EMOJI: dict[str, dict] = {e["id"]: e for e in _emoji.get("emoji", [])}


def emoji_path(emoji_id: str) -> str:
    """File of an emoji sticker. Only ids from the manifest are allowed."""
    if emoji_id not in EMOJI:
        raise KeyError(emoji_id)
    return str(ROOT / "static" / "emoji" / f"{emoji_id}.png")


# Emoji can't be drawn inside burned-in text (libass has no colour emoji), so they are
# removed from text lines. The browser uses the same ranges and shows a warning.
EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF☀-➿⬀-⯿⌀-⏿️‍⃣\U000E0020-\U000E007F]"
)


def strip_emoji(text: str) -> str:
    return EMOJI_RE.sub("", text)
