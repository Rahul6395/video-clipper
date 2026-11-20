"""
Download the text fonts (Google Fonts, SIL Open Font License) into static/fonts/
and write static/fonts/fonts.json – the ONE place the browser preview and the
ffmpeg/libass export get their font numbers from.

    python tools/make_fonts.py

What it does for each font:
  1. downloads the .ttf (and the licence) from github.com/google/fonts
  2. variable fonts (Montserrat, Noto Sans Devanagari) are cut to one fixed weight
  3. gives the font a unique family name ("vcf-<id>"), so libass and the browser
     always pick exactly this file (and a modified OFL font must not keep its original name)
  4. measures it with fontTools:
       ratio = (usWinAscent + usWinDescent) / unitsPerEm
     libass makes "font size" = ascent + descent, while CSS makes "font size" = 1 em.
     So ASS size = CSS px size * ratio gives the same letter size in both.

Needs: pip install fonttools   (only for this script, not for the server)
"""

from __future__ import annotations

import io
import json
import urllib.request
from pathlib import Path

from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "static" / "fonts"
TTF = OUT / "ttf"   # only font files here: libass tries to load EVERY file in its fontsdir
BASE = "https://raw.githubusercontent.com/google/fonts/main/ofl/"

# id, label shown in the app, folder in google/fonts, file, fixed axes for variable fonts, scripts
FONTS = [
    ("anton", "Anton", "anton", "Anton-Regular.ttf", None, ["latin"]),
    ("bebas", "Bebas Neue", "bebasneue", "BebasNeue-Regular.ttf", None, ["latin"]),
    ("montserrat-800", "Montserrat ExtraBold", "montserrat", "Montserrat[wght].ttf", {"wght": 800}, ["latin"]),
    ("montserrat-900", "Montserrat Black", "montserrat", "Montserrat[wght].ttf", {"wght": 900}, ["latin"]),
    ("poppins-700", "Poppins Bold", "poppins", "Poppins-Bold.ttf", None, ["latin"]),
    ("poppins-800", "Poppins ExtraBold", "poppins", "Poppins-ExtraBold.ttf", None, ["latin"]),
    ("bangers", "Bangers", "bangers", "Bangers-Regular.ttf", None, ["latin"]),
    ("noto-devanagari-700", "Noto Sans Devanagari Bold (Hindi)", "notosansdevanagari",
     "NotoSansDevanagari[wdth,wght].ttf", {"wght": 700, "wdth": 100}, ["devanagari", "latin"]),
]


def fetch(url: str) -> bytes:
    url = url.replace("[", "%5B").replace("]", "%5D")
    req = urllib.request.Request(url, headers={"User-Agent": "video-clipper-font-setup"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def rename(font: TTFont, family: str) -> None:
    """One simple family name everywhere; Regular style; not bold/italic (so libass Bold=0 finds it)."""
    name = font["name"]
    for rec in list(name.names):
        if rec.nameID in (1, 2, 3, 4, 6, 16, 17, 21, 22, 25):
            name.removeNames(nameID=rec.nameID)
    for nid, value in ((1, family), (2, "Regular"), (3, family), (4, family), (6, family)):
        name.setName(value, nid, 3, 1, 0x409)   # Windows, Unicode, English
        name.setName(value, nid, 1, 0, 0)       # Mac, Roman, English
    font["OS/2"].usWeightClass = 400
    font["OS/2"].fsSelection = (font["OS/2"].fsSelection & ~0b1100001) | 0b1000000   # REGULAR bit only
    font["head"].macStyle = 0
    if "STAT" in font:
        del font["STAT"]


def main() -> None:
    TTF.mkdir(parents=True, exist_ok=True)
    cache: dict[str, bytes] = {}
    entries = []
    for fid, label, folder, file, axes, scripts in FONTS:
        url = BASE + f"{folder}/{file}"
        data = cache.get(url) or fetch(url)
        cache[url] = data
        font = TTFont(io.BytesIO(data))
        if axes:
            font = instancer.instantiateVariableFont(font, axes)   # fixed weight
        family = f"vcf-{fid}"
        rename(font, family)
        out = TTF / f"{fid}.ttf"
        font.save(out)

        # the licence travels with the font
        lic = OUT / f"{folder}-OFL.txt"
        if not lic.exists():
            lic.write_bytes(fetch(BASE + f"{folder}/OFL.txt"))

        upm = font["head"].unitsPerEm
        os2 = font["OS/2"]
        entries.append({
            "id": fid, "label": label, "family": family, "file": f"ttf/{out.name}", "scripts": scripts,
            "license": lic.name,
            "asc": round(os2.usWinAscent / upm, 4),            # above the baseline, in em
            "desc": round(os2.usWinDescent / upm, 4),          # below the baseline, in em
            "ratio": round((os2.usWinAscent + os2.usWinDescent) / upm, 4),
            "cap": round(getattr(os2, "sCapHeight", 0) / upm or 0.7, 4),
        })
        print(f"{fid:22} ratio {entries[-1]['ratio']}  ({out.stat().st_size // 1024} KB)")

    (OUT / "fonts.json").write_text(json.dumps({
        "_comment": "Made by tools/make_fonts.py. Shared by the preview (browser) and the export (libass).",
        "default": "montserrat-900",
        "fontsdir": "static/fonts/ttf",
        "fonts": entries,
    }, indent=2), encoding="utf-8")
    print(f"wrote {OUT / 'fonts.json'}")


if __name__ == "__main__":
    main()
