"""
Publish Kit: for one clip, the AI suggests hooks, titles, a description, hashtags, tags and
thumbnail texts. The user picks / edits; the final text for each platform is built here too.

    kit (storage/sources/<id>/kits/<clip_id>.json):
      {clip_id, source_id, basic, provider, model, note, created, updated,
       fields: {
         hook:           {options: [5], chosen, value, locked}
         title:          {options: [5], chosen, value, locked}
         thumbnail_text: {options: [3], chosen, value, locked}
         description:    {value, locked}                     (hook line, context, CTA, credit)
         hashtags:       {value: {youtube: [], instagram: [], tiktok: [], facebook: []}, locked}
         tags:           {value: [], locked}                 (YouTube tags)
       }}

How one generation works (one LLM call per clip):
  1. the prompt = the clip's transcript with timestamps + the moment's reason / score + the channel
     profile + the limits from config/platform_limits.json + the honesty rule
  2. the answer is checked with Pydantic (KitAnswer)
  3. every limit is checked (characters as people see them, an emoji = 1) and banned words are
     looked for. Anything wrong -> ONE more call asks the AI to fix just those items
  4. whatever is still too long is cut cleanly at a word boundary; banned words are removed
  5. fields the user locked (edited / picked by hand) are kept as they are
No AI configured (or it failed) -> "basic suggestions" from the transcript's keywords.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Annotated, Any, Callable, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ..config import ROOT
from ..moments import text_signals
from ..moments.llm import LLMError, get_provider
from ..moments.llm.rank import call as llm_call
from ..moments.llm.rank import transcript_lines
from . import textutil as tu
from .profile import Profile, credit_line

LIMITS_FILE = ROOT / "config" / "platform_limits.json"
PLATFORMS = ("youtube", "instagram", "tiktok", "facebook")
FIELDS = ("hook", "title", "description", "hashtags", "tags", "thumbnail_text")
OPTIONS = {"hook": "hooks", "title": "titles", "thumbnail_text": "thumbnail_texts"}   # field -> AI key
BASIC_NOTE = "Basic suggestions (no AI is set up – see README, AI provider)"


class KitError(Exception):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


def limits() -> dict:
    """config/platform_limits.json, read every time (edit it, no restart needed)."""
    try:
        return json.loads(LIMITS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise KitError(f"config/platform_limits.json could not be read ({e})", 500)


# ------------------------------------------------------------------ the AI's answer

Str = Annotated[str, Field(max_length=3000)]


class KitAnswer(BaseModel):
    """What the AI returns. Lenient on counts (extra items are dropped later), strict on types."""
    model_config = ConfigDict(extra="ignore")
    hooks: Optional[Annotated[list[Str], Field(min_length=1, max_length=20)]] = None
    titles: Optional[Annotated[list[Str], Field(min_length=1, max_length=20)]] = None
    description: Optional[Str] = None
    hashtags: Optional[dict[Literal["youtube", "instagram", "tiktok", "facebook"],
                            Annotated[list[Str], Field(max_length=40)]]] = None
    tags: Optional[Annotated[list[Str], Field(max_length=60)]] = None
    thumbnail_texts: Optional[Annotated[list[Str], Field(min_length=1, max_length=20)]] = None

    @field_validator("hooks", "titles", "tags", "thumbnail_texts")
    @classmethod
    def _strip(cls, v):
        if v is None:
            return v
        out = [re.sub(r"\s+", " ", x).strip().strip('"').strip() for x in v]
        return [x for x in out if x]


def parse_json(text: str) -> dict:
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip())
    a, b = t.find("{"), t.rfind("}")
    if a < 0 or b <= a:
        raise LLMError("The AI answer was not JSON")
    try:
        return json.loads(t[a:b + 1])
    except ValueError as e:
        raise LLMError(f"The AI answer was not valid JSON ({e.msg})")


def parse_answer(text: str, need: tuple[str, ...]) -> KitAnswer:
    try:
        ans = KitAnswer.model_validate(parse_json(text))
    except ValidationError as e:
        raise LLMError(f"The AI answer had the wrong fields ({e.error_count()} problems)")
    missing = [k for k in need if not getattr(ans, k)]
    if missing:
        raise LLMError(f"The AI answer is missing: {', '.join(missing)}")
    return ans


# ------------------------------------------------------------------ the prompt

LANG = {
    "en": "Write everything in English.",
    "hi": "Write everything in Hindi, in Devanagari script.",
    "hinglish": "Write everything in Hinglish: Hindi and English mixed, ALL in Roman (Latin) letters, "
                "the way Indian creators write on social media. No Devanagari.",
}
TONE = {"hype": "hype and energetic", "funny": "funny and playful", "serious": "calm and serious"}


def system_prompt(L: dict) -> str:
    k, yt = L["kit"], L["youtube"]
    return f"""You write the publishing text for short vertical video clips (YouTube Shorts, Instagram Reels,
TikTok, Facebook Reels) cut from longer videos such as game streams and podcasts.

HONESTY RULE (most important): every title, hook and thumbnail text must match what REALLY happens
in the clip, as shown by its transcript. Do not invent events, results, names, numbers, prizes or
reactions that are not in the transcript. Curiosity is good; false claims and clickbait lies are not.
If the transcript is thin, stay general instead of making things up.

BE SPECIFIC: name what actually happens (the action, the play, the reaction, the quote), using words
from the transcript. Avoid empty titles like "Best moment", "Insane clip" or "You won't believe this".

Return ONLY one JSON object, no other text:
{{
  "hooks": [{k["hooks"]} short hook lines shown big at the top of the video in its first seconds:
            max {k["hook_words_max"]} words and {k["hook_chars_max"]} characters each, each in a DIFFERENT style:
            a question, a shock line, a curiosity gap, "wait for it", and one more],
  "titles": [{k["titles"]} titles, max {yt["title_max"]} characters, the most important words in the first {yt["title_visible"]}],
  "description": "{k["description_min"]}-{k["description_max"]} characters in total: the FIRST line is a strong hook,
                  then one or two lines of context. Do NOT add the call to action, credit or hashtags - they are added for you.",
  "hashtags": {{"youtube": [3-5], "instagram": [3-5], "tiktok": [3-5], "facebook": [3-5]}},
  "tags": [5-10 YouTube tags, plain words, all together max {yt["tags_total_max"]} characters],
  "thumbnail_texts": [{k["thumbnail_texts"]} big thumbnail texts of {k["thumbnail_words_min"]}-{k["thumbnail_words_max"]} words, different from the titles]
}}
Characters are counted as people see them (an emoji counts as 1). Hashtags without spaces."""


def user_prompt(ctx: dict, p: Profile, only: Optional[str] = None) -> str:
    lang = LANG.get(p.language) or (
        f"Write everything in the language of the clip (detected: {ctx.get('language') or 'unknown'}). "
        "For Hindi speech use Hinglish in Roman letters.")
    parts = [
        f"Channel: {p.channel_name or '(not set)'} · niche: {p.niche or 'short video clips'} · tone: {TONE[p.tone]}.",
        lang,
        f"Never use these words: {', '.join(p.banned_words)}." if p.banned_words else "",
        f"Clip: {ctx['start']:.1f}s - {ctx['end']:.1f}s of the source video ({ctx['end'] - ctx['start']:.0f} s long).",
        f"Why it was picked: {ctx.get('reason') or 'a strong moment'} (score {ctx.get('score') if ctx.get('score') is not None else '?'}/100).",
        "Transcript of the clip ([seconds] text):",
        transcript_lines(ctx["words"], ctx["start"], ctx["end"], pad=0.0),
    ]
    if only:
        parts.append(f"\nGive NEW, different suggestions for \"{only}\" only. Return JSON with just the key \"{only}\".")
    return "\n".join(x for x in parts if x)


# ------------------------------------------------------------------ limits: check, fix, cut

def _item_limits(L: dict) -> dict:
    k, yt = L["kit"], L["youtube"]
    return {"hooks": (k["hook_chars_max"], k["hook_words_max"]), "titles": (yt["title_max"], None),
            "thumbnail_texts": (k["thumbnail_chars_max"], k["thumbnail_words_max"])}


DEVANAGARI = re.compile(r"[ऀ-ॿ]")


def roman_only(p: Profile) -> bool:
    """English and Hinglish must be in Roman letters (models sometimes slip into Devanagari)."""
    return p.language in ("en", "hinglish")


def _script_problem(s: str, p: Profile) -> Optional[str]:
    if roman_only(p) and DEVANAGARI.search(s or ""):
        return "must be in Roman (Latin) letters, no Devanagari" if p.language == "hinglish" else "must be in English"
    return None


def problems(ans: KitAnswer, L: dict, p: Profile, body_max: int) -> dict[str, str]:
    """key ("hooks.2", "description") -> what is wrong with it."""
    out = {}
    for key, (chars, max_words) in _item_limits(L).items():
        for i, s in enumerate(getattr(ans, key) or []):
            why = []
            if tu.count(s) > chars:
                why.append(f"max {chars} characters (it has {tu.count(s)})")
            if max_words and len(tu.words(s)) > max_words:
                why.append(f"max {max_words} words")
            if tu.has_banned(s, p.banned_words):
                why.append("contains a banned word")
            if _script_problem(s, p):
                why.append(_script_problem(s, p))
            if why:
                out[f"{key}.{i}"] = ", ".join(why)
    if ans.description is not None:
        why = []
        if tu.count(ans.description) > body_max:
            why.append(f"max {body_max} characters (it has {tu.count(ans.description)})")
        if tu.has_banned(ans.description, p.banned_words):
            why.append("contains a banned word")
        if _script_problem(ans.description, p):
            why.append(_script_problem(ans.description, p))
        if why:
            out["description"] = ", ".join(why)
    return out


def _get(ans: KitAnswer, key: str) -> str:
    if "." in key:
        name, i = key.split(".")
        return getattr(ans, name)[int(i)]
    return getattr(ans, key)


def _set(ans: KitAnswer, key: str, value: str) -> None:
    if "." in key:
        name, i = key.split(".")
        getattr(ans, name)[int(i)] = value
    else:
        setattr(ans, key, value)


def shorten_prompt(bad: dict[str, str], ans: KitAnswer, p: Profile) -> str:
    lines = [f'- "{k}": {json.dumps(_get(ans, k), ensure_ascii=False)}  -> {why}' for k, why in bad.items()]
    banned = f" Never use: {', '.join(p.banned_words)}." if p.banned_words else ""
    return ("Some of your texts break the limits. Rewrite ONLY these, keeping the meaning and the honesty rule, "
            f"and return JSON {{\"items\": {{\"<key>\": \"<new text>\"}}}}.{banned}\n" + "\n".join(lines))


def finalize(ans: KitAnswer, L: dict, p: Profile, body_max: int) -> KitAnswer:
    """The last safety net: banned words out, everything cut cleanly to its limit, no duplicates."""
    for key, (chars, max_words) in _item_limits(L).items():
        items = getattr(ans, key)
        if items is None:
            continue
        clean = []
        for s in items:
            if _script_problem(s, p):
                continue                  # still the wrong script after the fix call: drop it (basic ones fill up)
            s = tu.remove_banned(s, p.banned_words)
            if max_words:
                s = tu.cut_words(s, max_words)
            s = tu.cut(s, chars)
            if s and s.lower() not in {c.lower() for c in clean}:
                clean.append(s)
        setattr(ans, key, clean)
    if ans.description is not None:
        if _script_problem(ans.description, p):
            ans.description = None        # build_fields() uses the basic description instead
        else:
            ans.description = tu.cut(tu.remove_banned(ans.description, p.banned_words), body_max)
    if ans.hashtags and roman_only(p):
        ans.hashtags = {k: [h for h in v if not DEVANAGARI.search(h)] for k, v in ans.hashtags.items()}
    return ans


# ------------------------------------------------------------------ basic suggestions (no AI)

HOOKS_BASIC = {
    "en": ["Wait for it…", "Did that really just happen?", "Nobody expected this", "Watch till the end", "This got crazy fast"],
    "hinglish": ["Ruko zara, dekho…", "Yeh sach mein hua?", "Kisi ne socha nahi tha", "End tak dekhna", "Yeh toh pagal tha"],
    "hi": ["रुको, देखो…", "क्या ये सच में हुआ?", "किसी ने सोचा नहीं था", "आख़िर तक देखो", "ये तो पागलपन था"],
}


def _lang_key(p: Profile, ctx: dict) -> str:
    if p.language in ("en", "hi", "hinglish"):
        return p.language
    return "hi" if ctx.get("language") == "hi" else "en"


def basic(ctx: dict, p: Profile, L: dict, body_max: int) -> KitAnswer:
    """Simple templates from the transcript's keywords. Honest by construction: only its own words."""
    text = " ".join(w["text"] for w in ctx["words"])
    if roman_only(p):    # Hindi speech + an English / Hinglish channel: keep only the Roman-letter words
        text = " ".join(w for w in text.split() if not DEVANAGARI.search(w))
    lang = _lang_key(p, ctx)
    hype = [phrase for _i, phrase in text_signals.find_hype(ctx["words"])] if ctx["words"] else []
    hype_words = {tu.norm_word(x) for ph in hype[:1] for x in ph.split()}
    kw = tu.keywords(text, 8, {tu.norm_word(x) for x in tu.words(p.channel_name)} | hype_words)
    cap = lambda s: s[:1].upper() + s[1:]  # noqa: E731
    top = " ".join(cap(k) for k in kw[:2])
    moment_title = (ctx.get("title") or "").strip()
    titles = [t for t in [
        f"{cap(hype[0])}! {top}".strip() if hype else "",
        f"{top} moment" if top else "",
        moment_title,
        f"When {kw[0]} happens…" if kw else "",
        f"{cap(p.niche)}: {top}".strip(": ") if p.niche and top else "",
        "You have to see this",
        "Best moment of the stream",
    ] if t][:L["kit"]["titles"]]
    hooks = ([f"{cap(hype[0])}?!"] if hype else []) + HOOKS_BASIC[lang]
    thumbs = [t for t in [
        f"{cap(hype[0])}!".upper() if hype else "",
        f"{kw[0]} {kw[1]}!".upper() if len(kw) >= 2 else "",
        "WAIT FOR IT", "NO WAY!", "TOO GOOD",
    ] if t and 2 <= len(tu.words(t)) <= 4]
    first = (hooks[0] if hooks else "Wait for it…")
    sentence = tu.cut(text, max(40, body_max - tu.count(first) - 40)) if text else ""
    context = sentence or (ctx.get("reason") or "")
    desc = f"{first}\n{context}".strip()
    tags_src = kw + [p.niche, p.channel_name, "shorts", "clips", "highlights"]
    hashtags = tu.clean_hashtags(hype[:2] + kw[:3] + ([p.niche.replace(" ", "")] if p.niche else []))
    return KitAnswer(hooks=hooks, titles=titles or ["Best moment"], description=desc,
                     hashtags={k: hashtags for k in PLATFORMS}, tags=[t for t in tags_src if t],
                     thumbnail_texts=thumbs or ["WAIT FOR IT"])


# ------------------------------------------------------------------ description + platform texts

def description_extras(p: Profile, credit: Optional[dict]) -> str:
    return "\n".join(x for x in (p.cta.strip(), credit_line(p, credit)) if x)


def body_max(L: dict, p: Profile, credit: Optional[dict]) -> int:
    extras = description_extras(p, credit)
    return max(60, L["kit"]["description_max"] - (tu.count(extras) + 2 if extras else 0))


def compose_description(body: str, p: Profile, credit: Optional[dict]) -> str:
    extras = description_extras(p, credit)
    return f"{body.strip()}\n\n{extras}".strip() if extras else body.strip()


def platform_hashtags(ans_tags: dict, p: Profile, L: dict) -> dict:
    out = {}
    for plat in PLATFORMS:
        lim = L[plat]
        first = list(lim.get("always_hashtags", [])) + p.always_hashtags
        out[plat] = tu.merge_hashtags(first, (ans_tags or {}).get(plat, []), lim["hashtags_max"], p.banned_words)
    return out


def platform_texts(kit: dict, p: Profile, L: dict) -> dict:
    """The final text for every platform, exactly as it should be pasted (and as in the .txt files)."""
    f = kit["fields"]
    title, desc = f["title"]["value"] or "", f["description"]["value"] or ""
    tags_in = f["tags"]["value"] or []
    out = {}
    for plat in PLATFORMS:
        lim, warn = L[plat], []
        given = f["hashtags"]["value"].get(plat, [])
        cap = lim.get("hashtags_hard_max", lim["hashtags_max"])
        first = list(lim.get("always_hashtags", []))
        tags_h = tu.merge_hashtags(first, given, cap, p.banned_words)
        if len(tu.clean_hashtags(first + given)) > cap:
            warn.append(f"Only {cap} hashtags are allowed – the rest were left out")
        if plat == "youtube":
            if len(tags_h) > lim["hashtags_max"]:
                warn.append(f"{lim['hashtags_min']}–{lim['hashtags_max']} hashtags work best on Shorts")
            t = title
            if tu.count(t) > lim["title_max"]:
                t = tu.cut(t, lim["title_max"])
                warn.append(f"The title was cut to {lim['title_max']} characters")
            elif tu.count(t) > lim["title_visible"]:
                warn.append(f"Only the first {lim['title_visible']} characters of the title show on Shorts")
            d = _with_hashtags(desc, tags_h, lim["description_max"], warn)
            tags = tu.clean_tags(tags_in, lim["tags_max"], lim["tags_total_max"], p.banned_words)
            if len(tags) < len(tags_in):
                warn.append(f"Tags: max {lim['tags_max']} tags and {lim['tags_total_max']} characters – some were left out")
            text = f"TITLE\n{t}\n\nDESCRIPTION\n{d}\n\nTAGS\n{', '.join(tags)}\n"
            out[plat] = {"label": lim["label"], "title": t, "description": d, "tags": tags, "hashtags": tags_h,
                         "text": text, "warnings": warn}
        else:
            caption = _with_hashtags(desc, tags_h, lim["caption_max"], warn)
            out[plat] = {"label": lim["label"], "caption": caption, "hashtags": tags_h, "text": caption + "\n",
                         "warnings": warn}
    return out


def _with_hashtags(desc: str, tags: list[str], limit: int, warn: list[str]) -> str:
    """description + a hashtag line, at most `limit` characters (the description is cut, the hashtags stay)."""
    tail = " ".join(tags)
    room = limit - (tu.count(tail) + 2 if tail else 0)
    d = desc
    if tu.count(d) > room:
        d = tu.cut(d, max(0, room))
        warn.append(f"The text was cut to fit {limit} characters")
    return f"{d}\n\n{tail}".strip() if tail else d


# ------------------------------------------------------------------ store

class KitStore:
    def __init__(self):
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def lock(self, clip_id: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(clip_id, threading.Lock())

    @staticmethod
    def path(folder: Path, clip_id: str) -> Path:
        return folder / "kits" / f"{clip_id}.json"

    def load(self, folder: Path, clip_id: str) -> Optional[dict]:
        try:
            return json.loads(self.path(folder, clip_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def save(self, folder: Path, kit: dict) -> dict:
        path = self.path(folder, kit["clip_id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        kit["updated"] = time.time()
        tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(kit, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)
        return kit


# ------------------------------------------------------------------ generation

def _timeout() -> float:
    try:
        return float(os.environ.get("LLM_TIMEOUT", 60))
    except ValueError:
        return 60.0


def ask_ai(ctx: dict, p: Profile, L: dict, cache_dir: Optional[Path], bmax: int,
           only: Optional[str] = None, use_cache: bool = True) -> tuple[KitAnswer, dict]:
    """One AI answer (+ at most one "fix these" call). Raises LLMError when the AI cannot be used."""
    prov = get_provider()
    if prov.name == "none":
        raise LLMError(BASIC_NOTE)
    system, user = system_prompt(L), user_prompt(ctx, p, only)
    need = (only,) if only else ("hooks", "titles", "description", "thumbnail_texts")
    key = hashlib.sha256(f"{prov.name}|{prov.model}|{system}|{user}".encode()).hexdigest()[:24]
    cfile = cache_dir / f"kit_{key}.json" if cache_dir else None
    raw = None
    if use_cache and cfile and cfile.exists():
        raw = cfile.read_text(encoding="utf-8")
    if raw is None:
        raw = llm_call(prov, system, user, _timeout())
    ans = parse_answer(raw, need)
    if cfile:
        cfile.parent.mkdir(parents=True, exist_ok=True)
        cfile.write_text(raw, encoding="utf-8")
    calls = 1
    bad = problems(ans, L, p, bmax)
    if bad:
        try:   # one chance to fix it; if that fails, finalize() cuts cleanly
            fixed = parse_json(llm_call(prov, system, user + "\n\n" + shorten_prompt(bad, ans, p), _timeout()))
            calls += 1
            for k, v in (fixed.get("items") or {}).items():
                if k in bad and isinstance(v, str) and v.strip():
                    _set(ans, k, v.strip())
        except LLMError:
            pass
    return ans, {"provider": prov.name, "model": prov.model, "calls": calls, "fixed": sorted(bad)}


def _option_field(items: list[str], n: int, old: Optional[dict]) -> dict:
    items = items[:n]
    return {"options": items, "chosen": 0 if items else None, "value": items[0] if items else "", "locked": False}


def build_fields(ans: KitAnswer, ctx: dict, p: Profile, L: dict, credit: Optional[dict], bmax: int) -> dict:
    """KitAnswer (already finalized) -> the kit's fields. Missing pieces come from the basic suggestions."""
    fill = basic(ctx, p, L, bmax)
    fill = finalize(fill, L, p, bmax)
    k = L["kit"]

    def opts(key, n):
        mine = list(getattr(ans, key) or [])
        for x in getattr(fill, key):
            if len(mine) >= n:
                break
            if x.lower() not in {m.lower() for m in mine}:
                mine.append(x)
        return mine

    yt = L["youtube"]
    return {
        "hook": _option_field(opts("hooks", k["hooks"]), k["hooks"], None),
        "title": _option_field(opts("titles", k["titles"]), k["titles"], None),
        "thumbnail_text": _option_field(opts("thumbnail_texts", k["thumbnail_texts"]), k["thumbnail_texts"], None),
        "description": {"value": compose_description(ans.description or fill.description or (fill.hooks or [""])[0], p, credit),
                        "locked": False},
        "hashtags": {"value": platform_hashtags(ans.hashtags or fill.hashtags, p, L), "locked": False},
        "tags": {"value": tu.clean_tags((ans.tags or []) + (fill.tags or []), yt["tags_max"], yt["tags_total_max"],
                                        p.banned_words), "locked": False},
    }


def generate(ctx: dict, p: Profile, credit: Optional[dict], old: Optional[dict], cache_dir: Optional[Path],
             regenerate: bool = False) -> dict:
    """A new kit for the clip. Locked fields of `old` are kept."""
    L = limits()
    bmax = body_max(L, p, credit)
    note, meta = None, {"provider": "none", "model": "", "calls": 0, "fixed": []}
    try:
        ans, meta = ask_ai(ctx, p, L, cache_dir, bmax, use_cache=not regenerate)
        basic_ = False
    except LLMError as e:
        ans, basic_ = basic(ctx, p, L, bmax), True
        note = str(e) if str(e) == BASIC_NOTE else f"The AI could not be used ({e}) – basic suggestions instead"
    ans = finalize(ans, L, p, bmax)
    fields = build_fields(ans, ctx, p, L, credit, bmax)
    if old:
        for name in FIELDS:
            if old["fields"].get(name, {}).get("locked"):
                fields[name] = old["fields"][name]
    if not ctx["words"]:
        note = (note + " · " if note else "") + "This clip has no transcript: the suggestions are only general"
    return {"clip_id": ctx["clip_id"], "source_id": ctx["source_id"], "basic": basic_, "note": note,
            "provider": meta["provider"], "model": meta["model"], "ai_calls": meta["calls"], "fixed": meta["fixed"],
            "start": ctx["start"], "end": ctx["end"], "created": (old or {}).get("created") or time.time(),
            "fields": fields}


def regenerate_field(kit: dict, field: str, ctx: dict, p: Profile, credit: Optional[dict],
                     cache_dir: Optional[Path]) -> dict:
    """New suggestions for ONE field (the user pressed its Regenerate). It is unlocked afterwards."""
    L = limits()
    bmax = body_max(L, p, credit)
    key = {"hook": "hooks", "title": "titles", "thumbnail_text": "thumbnail_texts", "description": "description",
           "hashtags": "hashtags", "tags": "tags"}[field]
    try:
        ans, _meta = ask_ai(ctx, p, L, cache_dir, bmax, only=key, use_cache=False)
        note = None
    except LLMError as e:
        ans = basic(ctx, p, L, bmax)
        # basic suggestions are always the same: show the next ones first, so the button does something
        old_opts = kit["fields"].get(field, {}).get("options")
        if old_opts and getattr(ans, key):
            items = getattr(ans, key)
            setattr(ans, key, items[1:] + items[:1])
        note = str(e) if str(e) == BASIC_NOTE else f"The AI could not be used ({e}) – basic suggestions instead"
    ans = finalize(ans, L, p, bmax)
    new = build_fields(ans, ctx, p, L, credit, bmax)[field]
    kit["fields"][field] = new
    kit["note"] = note
    return kit


# ------------------------------------------------------------------ edits (PATCH)

class FieldEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: Any = None
    chosen: Optional[Annotated[int, Field(ge=0, le=20)]] = None
    locked: Optional[bool] = None


class KitPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fields: dict[Literal["hook", "title", "description", "hashtags", "tags", "thumbnail_text"], FieldEdit]


MAX_TEXT = 10000


def apply_patch(kit: dict, patch: KitPatch) -> dict:
    """Edits from the user. A new value or a picked option locks the field (unless locked is sent)."""
    for name, e in patch.fields.items():
        f = kit["fields"][name]
        touched = False
        if e.chosen is not None:
            if "options" not in f:
                raise KitError(f"{name}: has no options to choose from")
            if e.chosen >= len(f["options"]):
                raise KitError(f"{name}: there is no option {e.chosen + 1} (only {len(f['options'])})")
            f["chosen"], f["value"], touched = e.chosen, f["options"][e.chosen], True
        if e.value is not None:
            f["value"] = _check_value(name, e.value)
            if "options" in f:
                f["chosen"] = f["options"].index(f["value"]) if f["value"] in f["options"] else None
            touched = True
        if e.locked is not None:
            f["locked"] = e.locked
        elif touched:
            f["locked"] = True
    return kit


def _check_value(name: str, v: Any):
    if name in ("hook", "title", "description", "thumbnail_text"):
        if not isinstance(v, str):
            raise KitError(f"{name}: must be text")
        if len(v) > MAX_TEXT:
            raise KitError(f"{name}: is far too long")
        return v.strip() if name != "description" else v.strip("\n ")
    if name == "tags":
        if not isinstance(v, list) or not all(isinstance(x, str) and len(x) <= 100 for x in v) or len(v) > 50:
            raise KitError("tags: must be a list of up to 50 short texts")
        return [x.strip() for x in v if x.strip()]
    if name == "hashtags":
        if not isinstance(v, dict) or set(v) - set(PLATFORMS):
            raise KitError(f"hashtags: must be {{platform: [...]}} with platforms {', '.join(PLATFORMS)}")
        out = {}
        for plat in PLATFORMS:
            items = v.get(plat, [])
            if not isinstance(items, list) or len(items) > 30 or not all(isinstance(x, str) and len(x) <= 100 for x in items):
                raise KitError(f"hashtags.{plat}: must be a list of up to 30 hashtags")
            out[plat] = tu.clean_hashtags(items)
        return out
    raise KitError(f"unknown field {name}")


def field_limits(L: dict) -> dict:
    """The limits the browser shows next to each field (live counters)."""
    k, yt = L["kit"], L["youtube"]
    return {
        "hook": {"chars": k["hook_chars_max"], "words": k["hook_words_max"]},
        "title": {"chars": yt["title_max"], "visible": yt["title_visible"]},
        "description": {"chars": k["description_max"], "min": k["description_min"]},
        "thumbnail_text": {"chars": k["thumbnail_chars_max"], "words": k["thumbnail_words_max"]},
        "tags": {"total": yt["tags_total_max"], "count": yt["tags_max"]},
        "hashtags": {plat: L[plat].get("hashtags_hard_max", L[plat]["hashtags_max"]) for plat in PLATFORMS},
        "captions": {plat: L[plat].get("caption_max", L[plat].get("description_max")) for plat in PLATFORMS},
    }


def public(kit: dict, p: Profile) -> dict:
    L = limits()
    return {**kit, "platforms": platform_texts(kit, p, L), "limits": field_limits(L)}


def estimate(clips: int, seconds: float) -> dict:
    """Rough tokens: the prompt (~900) + the transcript (~2.5 words/s, ~1.4 tokens/word); ~700 out."""
    from ..moments import llm
    inp = int(clips * (900 + seconds * 2.5 * 1.4))
    out = int(clips * 700)
    try:
        prov = get_provider()
        name, model, paid = prov.name, prov.model, prov.paid
    except LLMError:
        name, model, paid = "none", "", False
    pr = llm.prices(model) if paid else (0.0, 0.0)
    cost = None if pr is None else round(inp / 1e6 * pr[0] + out / 1e6 * pr[1], 4)
    return {"provider": name, "model": model, "enabled": name != "none", "paid": paid, "clips": clips,
            "input_tokens": inp, "output_tokens": out, "cost_usd": cost, "price_known": pr is not None}
