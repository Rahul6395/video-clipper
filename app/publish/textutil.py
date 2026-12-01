"""
Text helpers for the Publish Kit: count characters the way people see them, cut cleanly,
remove banned words, find keywords, and clean hashtags / tags.

"Characters" = grapheme clusters (what the eye sees as one character), like the browser's
Intl.Segmenter: 👍🏽, 👨‍👩‍👧, 🇮🇳, 1️⃣ and a Hindi conjunct such as क्ष each count as 1.
Python has no grapheme splitter built in, so graphemes() follows the Unicode rules that matter
for titles and captions (marks, ZWJ, variation selectors, skin tones, flags, tags, Indic conjuncts).
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter

ZWJ = "‍"
# the virama (halant) of the Indic scripts: consonant + virama + consonant = one cluster (UAX 29 GB9c)
VIRAMAS = {"्", "্", "੍", "્", "୍", "்", "్", "್", "്"}


def _extends(ch: str) -> bool:
    """Does this character stick to the one before it?"""
    o = ord(ch)
    return (unicodedata.category(ch) in ("Mn", "Mc", "Me")
            or ch == ZWJ
            or 0xFE00 <= o <= 0xFE0F or 0xE0100 <= o <= 0xE01EF     # variation selectors
            or 0x1F3FB <= o <= 0x1F3FF                               # skin tones
            or 0xE0020 <= o <= 0xE007F)                              # tag characters (flags like 🏴󠁧󠁢󠁳󠁣󠁴󠁿)


def _ri(ch: str) -> bool:
    return 0x1F1E6 <= ord(ch) <= 0x1F1FF    # regional indicator (two of them = a flag)


def graphemes(s: str) -> list[str]:
    out: list[str] = []
    ri_run = 0
    for ch in s or "":
        if out:
            prev = out[-1]
            join = (_extends(ch)
                    or (prev[-1] == ZWJ and not ch.isspace())                       # emoji ZWJ sequences
                    or (prev[-1] in VIRAMAS and unicodedata.category(ch) == "Lo")   # Indic conjuncts
                    or (prev[-1] == "\r" and ch == "\n")
                    or (_ri(ch) and ri_run % 2 == 1))                                # the 2nd half of a flag
            if join:
                out[-1] = prev + ch
                ri_run = ri_run + 1 if _ri(ch) else ri_run
                continue
        out.append(ch)
        ri_run = 1 if _ri(ch) else 0
    return out


def count(s: str) -> int:
    return len(graphemes(s))


def words(s: str) -> list[str]:
    return (s or "").split()


def cut(s: str, limit: int) -> str:
    """
    At most `limit` characters, cut at a word boundary (no half words, no trailing
    comma / dash). Only a single word longer than the limit is cut inside the word.
    """
    s = (s or "").strip()
    g = graphemes(s)
    if len(g) <= limit:
        return s
    head = g[:limit]
    if not g[limit].isspace():               # we are inside a word: go back to the last space
        spaces = [i for i, x in enumerate(head) if x.isspace()]
        if spaces and spaces[-1] >= limit * 0.4:
            head = head[:spaces[-1]]
    return "".join(head).rstrip(" \t\n,;:-–—|/·").rstrip()


def cut_words(s: str, max_words: int) -> str:
    w = words(s)
    return " ".join(w[:max_words]) if len(w) > max_words else (s or "").strip()


# ------------------------------------------------------------------ banned words

_WORD_CHARS = r"\wऀ-ॿ"   # \w misses Hindi vowel signs, so add the whole Devanagari block


def _banned_re(banned: list[str]):
    items = sorted({b.strip().lower() for b in banned if b and b.strip()}, key=len, reverse=True)
    if not items:
        return None
    alt = "|".join(re.escape(b) for b in items)
    return re.compile(rf"(?<![{_WORD_CHARS}])(?:{alt})(?![{_WORD_CHARS}])", re.IGNORECASE)


def has_banned(s: str, banned: list[str]) -> bool:
    r = _banned_re(banned)
    return bool(r and r.search(s or ""))


def remove_banned(s: str, banned: list[str]) -> str:
    r = _banned_re(banned)
    if not r:
        return s
    out = r.sub("", s or "")
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r" +([,.!?…])", r"\1", out)
    out = re.sub(r"[,;:]+([!?.…])", r"\1", out)          # "crazy, !" -> "crazy!"
    return re.sub(r"^[\s,;:]+", "", out).strip()


# ------------------------------------------------------------------ keywords

STOP = set("""
a an the and or but if then so of to in on at by for with from up down out over under about into onto as is are was
were be been being am do does did done have has had having it its it's this that these those there here what which who
whom whose when where why how all any both each few more most other some such no nor not only own same than too very can
will just should now i me my we our you your he him his she her they them their oh uh um yeah yes okay ok like get got
go going gonna wanna know think really one two would could also let lets let's don't dont i'm im you're youre that's
thats it's its what's whats there's theres can't cant won't wont didn't didnt is isn't
hai hain ho tha thi the ka ki ke ko se mein me par aur ya to bhi na nahi kya kyu kyun yeh ye woh wo kuch koi ek
bas abhi phir toh haan han accha acha matlab yaar bhai
है हैं हो था थी थे का की के को से में पर और या तो भी ना नहीं क्या क्यों यह ये वह वो कुछ कोई एक बस अभी फिर हाँ
""".split())


def norm_word(w: str) -> str:
    return re.sub(rf"[^{_WORD_CHARS}']", "", (w or "").lower()).strip("'")


def keywords(text: str, n: int = 8, extra_stop: set[str] | None = None) -> list[str]:
    """The most used real words (no filler / stop words), most used first, ties by first use."""
    stop = STOP | (extra_stop or set())
    seen: dict[str, int] = {}
    cnt: Counter = Counter()
    for i, raw in enumerate(words(text)):
        w = norm_word(raw)
        if len(w) < 3 or w in stop or w.isdigit():
            continue
        cnt[w] += 1
        seen.setdefault(w, i)
    return sorted(cnt, key=lambda w: (-cnt[w], seen[w]))[:n]


# ------------------------------------------------------------------ hashtags + tags

def hashtag(s: str) -> str:
    """'No Way!' -> '#noway' ; '#Gaming' -> '#gaming'. Empty when nothing usable is left."""
    body = re.sub(rf"[^{_WORD_CHARS}]", "", (s or "").lstrip("#"))
    return f"#{body.lower()}" if body and not body.isdigit() else ""


def clean_hashtags(items: list[str], banned: list[str] = ()) -> list[str]:
    out, seen = [], set()
    for it in items or []:
        h = hashtag(it)
        if h and h not in seen and not has_banned(h[1:], banned):
            seen.add(h)
            out.append(h)
    return out


def merge_hashtags(first: list[str], rest: list[str], limit: int, banned: list[str] = ()) -> list[str]:
    """first (always-include) come first and are dropped last; rest fill up to the limit."""
    keep = clean_hashtags(first, banned)[:limit]
    for h in clean_hashtags(rest, banned):
        if len(keep) >= limit:
            break
        if h not in keep:
            keep.append(h)
    return keep


def tags_length(tags: list[str]) -> int:
    """How YouTube counts the tags box: commas between tags, and quotes around tags with a space."""
    return sum(count(t) + (2 if " " in t else 0) for t in tags) + max(0, len(tags) - 1)


def clean_tags(items: list[str], max_count: int, max_total: int, banned: list[str] = ()) -> list[str]:
    out, seen = [], set()
    for it in items or []:
        t = re.sub(r"\s+", " ", str(it).replace(",", " ").replace("#", "")).strip()
        if not t or t.lower() in seen or has_banned(t, banned):
            continue
        if len(out) >= max_count or tags_length(out + [t]) > max_total:
            continue                      # too long: try the next (shorter) one
        seen.add(t.lower())
        out.append(t)
    return out
