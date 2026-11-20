"""
Download a set of popular emoji as PNG images (Noto Emoji by Google, Apache License 2.0)
into static/emoji/ and write static/emoji/emoji.json (the manifest).

    python tools/make_emoji.py

Emoji are added to a video as stickers (image layers), because FFmpeg's text engine
(libass) cannot draw colour emoji inside text. The server only accepts emoji ids that
are in emoji.json – it never takes a file path from the browser.

    static/emoji/<id>.png        320 px, used for the export
    static/emoji/thumbs/<id>.png  64 px, used in the picker
    id = the code points in hex, joined with "_" (e.g. "1f525" for 🔥)
"""

from __future__ import annotations

import io
import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "static" / "emoji"
SRC = "https://raw.githubusercontent.com/googlefonts/noto-emoji/main/2D/png/512/emoji_u{}.png"
LICENSE = "https://raw.githubusercontent.com/googlefonts/noto-emoji/main/LICENSE"

# category -> "emoji name, name, …" (the names are used for search)
EMOJI = {
    "Smileys": [
        ("😀", "grinning smile happy"), ("😂", "joy laughing tears lol"), ("🤣", "rofl rolling laughing"),
        ("😅", "sweat smile nervous"), ("😊", "blush smile"), ("😍", "heart eyes love"), ("🥰", "love hearts"),
        ("😘", "kiss"), ("😎", "cool sunglasses"), ("🤩", "star struck wow"), ("🥳", "party celebrate"),
        ("😏", "smirk"), ("🤔", "thinking hmm"), ("🤨", "raised eyebrow sus"), ("😐", "neutral"),
        ("🙄", "eye roll"), ("😴", "sleeping zzz"), ("😱", "scream shock"), ("😭", "crying sob"),
        ("😡", "angry rage"), ("🤯", "mind blown"), ("😳", "flushed embarrassed"), ("🥺", "pleading puppy eyes"),
        ("😬", "grimacing awkward"), ("🤫", "shush quiet"), ("🤡", "clown"), ("💀", "skull dead"),
        ("👻", "ghost boo"), ("👽", "alien"), ("🤖", "robot"), ("😈", "devil evil"), ("🙈", "see no evil monkey"),
    ],
    "Hands": [
        ("👍", "thumbs up like yes"), ("👎", "thumbs down dislike no"), ("👏", "clap applause"),
        ("🙌", "raised hands hooray"), ("👋", "wave hello bye"), ("✌", "victory peace"), ("🤞", "fingers crossed luck"),
        ("👌", "ok perfect"), ("🤙", "call me shaka"), ("💪", "muscle strong flex"), ("🙏", "pray please thanks"),
        ("👀", "eyes look"), ("🤝", "handshake deal"), ("👉", "point right"), ("👈", "point left"),
        ("👆", "point up"), ("👇", "point down"), ("☝", "index up first"), ("✋", "hand stop high five"),
        ("🫡", "salute"),
    ],
    "Hearts & signs": [
        ("❤", "red heart love"), ("🧡", "orange heart"), ("💛", "yellow heart"), ("💚", "green heart"),
        ("💙", "blue heart"), ("💜", "purple heart"), ("🖤", "black heart"), ("🤍", "white heart"),
        ("💔", "broken heart"), ("💯", "hundred 100 perfect"), ("🔥", "fire lit hot"), ("✨", "sparkles magic"),
        ("⭐", "star"), ("🌟", "glowing star"), ("💥", "boom collision"), ("💢", "anger"), ("💬", "speech bubble chat"),
        ("💭", "thought bubble"), ("❗", "exclamation important"), ("❓", "question"), ("‼", "double exclamation"),
        ("✅", "check done yes"), ("❌", "cross wrong no"), ("⚠", "warning"), ("🚫", "prohibited no"),
        ("🔴", "red circle live rec"), ("🟢", "green circle online"), ("🆕", "new"), ("🆒", "cool"), ("🔞", "eighteen adult"),
        ("⬆", "arrow up"), ("⬇", "arrow down"), ("➡", "arrow right"), ("⬅", "arrow left"), ("↗", "arrow up right"),
        ("🔝", "top"), ("🔜", "soon"), ("🔄", "repeat refresh"),
    ],
    "Animals & nature": [
        ("🐶", "dog puppy"), ("🐱", "cat kitty"), ("🦁", "lion"), ("🐸", "frog"), ("🐵", "monkey"),
        ("🦄", "unicorn"), ("🐍", "snake"), ("🐐", "goat goat"), ("🦈", "shark"), ("🐔", "chicken"),
        ("🌈", "rainbow"), ("☀", "sun sunny"), ("🌙", "moon night"), ("⚡", "lightning zap fast"), ("❄", "snowflake cold"),
        ("🌊", "wave water"), ("🌹", "rose flower"), ("🌵", "cactus"), ("🍀", "clover luck"), ("🌍", "earth world globe"),
    ],
    "Food": [
        ("🍕", "pizza"), ("🍔", "burger"), ("🍟", "fries"), ("🌮", "taco"), ("🍿", "popcorn movie"),
        ("🍩", "donut"), ("🍪", "cookie"), ("🎂", "cake birthday"), ("🍦", "ice cream"), ("🍎", "apple"),
        ("🍌", "banana"), ("🍉", "watermelon"), ("🌶", "hot pepper spicy"), ("☕", "coffee tea"), ("🍺", "beer"),
        ("🥤", "soda drink"), ("🍷", "wine"), ("🍫", "chocolate"),
    ],
    "Games & fun": [
        ("🎮", "game controller gaming"), ("🕹", "joystick arcade"), ("🏆", "trophy win champion"), ("🥇", "gold medal first"),
        ("🎯", "target bullseye"), ("⚽", "soccer football"), ("🏀", "basketball"), ("🏈", "american football"),
        ("🎲", "dice"), ("♟", "chess"), ("🎉", "party popper celebrate"), ("🎊", "confetti"), ("🎁", "gift present"),
        ("🎵", "music note"), ("🎶", "music notes"), ("🎤", "microphone sing"), ("🎧", "headphones"),
        ("🎬", "clapper movie"), ("📸", "camera flash photo"), ("🎥", "movie camera"), ("🏁", "finish flag race"),
        ("🚀", "rocket launch"), ("🛸", "ufo"), ("🏎", "racing car"), ("⚔", "swords fight"), ("🛡", "shield"),
        ("💣", "bomb"), ("🧠", "brain smart"), ("👑", "crown king queen"),
    ],
    "Objects": [
        ("💰", "money bag"), ("💵", "dollar cash"), ("💎", "gem diamond"), ("📈", "chart up stonks"), ("📉", "chart down"),
        ("🔔", "bell notification subscribe"), ("📢", "loudspeaker announcement"), ("📣", "megaphone"),
        ("🔊", "loud sound"), ("🔇", "mute"), ("💡", "light bulb idea"), ("🔑", "key"), ("🔒", "lock"),
        ("⏰", "alarm clock"), ("⏳", "hourglass time"), ("📱", "phone mobile"), ("💻", "laptop"), ("🖥", "computer desktop"),
        ("📌", "pin"), ("📍", "location pin"), ("🗿", "moai"), ("🧨", "firecracker"), ("🎈", "balloon"), ("🪄", "magic wand"),
    ],
}


def emoji_id(ch: str) -> str:
    """🔥 -> '1f525'. The variation selector (FE0F) is not part of the file name."""
    return "_".join(f"{ord(c):x}" for c in ch if ord(c) != 0xFE0F)


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "video-clipper-emoji-setup"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def save(item):
    cat, ch, names = item
    eid = emoji_id(ch)
    im = Image.open(io.BytesIO(fetch(SRC.format(eid)))).convert("RGBA")
    im.resize((320, 320), Image.LANCZOS).save(OUT / f"{eid}.png", optimize=True)
    im.resize((64, 64), Image.LANCZOS).save(OUT / "thumbs" / f"{eid}.png", optimize=True)
    # emoji below U+1F000 need FE0F to show as colour emoji in the browser
    char = ch + ("️" if len(ch) == 1 and ord(ch) < 0x1F000 else "")
    return {"id": eid, "char": char, "name": names.split()[0], "keywords": names, "category": cat}


def main() -> None:
    (OUT / "thumbs").mkdir(parents=True, exist_ok=True)
    items = [(cat, ch, names) for cat, lst in EMOJI.items() for ch, names in lst]
    with ThreadPoolExecutor(8) as pool:
        entries = list(pool.map(save, items))
    (OUT / "LICENSE-noto-emoji.txt").write_bytes(fetch(LICENSE))
    (OUT / "emoji.json").write_text(json.dumps({
        "_comment": "Made by tools/make_emoji.py. Images: Noto Emoji by Google, Apache License 2.0.",
        "categories": list(EMOJI),
        "emoji": entries,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    size = sum(f.stat().st_size for f in OUT.rglob("*.png"))
    print(f"{len(entries)} emoji, {size / 1024 / 1024:.1f} MB")


if __name__ == "__main__":
    main()
