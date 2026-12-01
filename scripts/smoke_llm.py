"""
Smoke test for the REAL AI provider (costs a few cents with a paid one): one Publish Kit call per
sample transcript, printed so you can judge the quality quickly without the UI.

    venv\\Scripts\\python.exe scripts\\smoke_llm.py                 # English + Hinglish (2 calls)
    venv\\Scripts\\python.exe scripts\\smoke_llm.py --lang en       # only English (1 call)
    venv\\Scripts\\python.exe scripts\\smoke_llm.py --transcript my_clip.txt --lang hinglish

It reads LLM_PROVIDER / LLM_MODEL / LLM_API_KEY from .env (like the app). With LLM_PROVIDER=none it
stops and says what to set. It is NOT a test (pytest never collects it): nothing here runs in the
normal test suite.

For each sample it prints: the hooks, titles, thumbnail texts, description, hashtags and tags as
the AI gave them, which limits they broke (before the one "fix these" call), and the final kit
after the fix + clean cut, with the character counts (an emoji = 1).
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if os.environ.get("PYTEST_CURRENT_TEST"):          # never inside the test suite
    sys.exit("smoke_llm.py makes real AI calls; it does not run under pytest")

from app import config  # noqa: E402,F401  (loads .env)
from app.moments.llm import LLMError, get_provider  # noqa: E402
from app.publish import kit as kit_mod  # noqa: E402
from app.publish import textutil as tu  # noqa: E402
from app.publish.profile import Profile  # noqa: E402

SAMPLES = {
    "en": """okay okay this is the last try on the boss, chat, I swear. he's at like five percent. no shield,
no potions, I literally have one heart left. wait wait wait he's doing the slam, jump, JUMP! oh my god
I dodged it, I actually dodged it. hit him hit him hit him. no way. NO WAY BRO. he's down! we beat him
on the last heart! chat I'm shaking, that was the impossible jump, nobody does that jump. clip it, clip it.""",
    "hinglish": """bhai bas ek last try, boss ka health dekho sirf paanch percent bacha hai. mere paas ek hi life hai
yaar, koi potion nahi. ruko ruko woh slam kar raha hai, jump, JUMP! arre bhai maine dodge kar diya,
sach mein dodge ho gaya. maaro maaro maaro. no way. bhai ye kya hua! boss gir gaya! last life pe
jeet gaye! chat mere haath kaanp rahe hain, ye impossible jump tha, koi nahi karta ye jump. clip karo.""",
}


def words_of(text: str, seconds: float = 45.0) -> list[dict]:
    """Spread the words evenly over `seconds` (like a transcript with timestamps)."""
    ws = text.split()
    step = seconds / max(1, len(ws))
    return [{"text": w, "start": round(i * step, 2), "end": round(i * step + step * 0.8, 2)} for i, w in enumerate(ws)]


def show(title: str, items, limit=None, words_max=None):
    print(f"\n  {title}:")
    for x in items if isinstance(items, list) else [items]:
        n = tu.count(x)
        flag = ""
        if limit and n > limit:
            flag += f"  <-- {n} > {limit} chars"
        if words_max and len(x.split()) > words_max:
            flag += f"  <-- {len(x.split())} > {words_max} words"
        print(f"    [{n:3}] {x}{flag}")


def run(lang: str, text: str, niche: str):
    L = kit_mod.limits()
    p = Profile(channel_name="SmokeTest", niche=niche, language=lang, tone="hype")
    ctx = {"clip_id": "0" * 12, "source_id": "smoke", "start": 0.0, "end": 45.0, "words": words_of(text),
           "language": "en", "reason": "loud reaction, hype words", "score": 88, "title": ""}
    bmax = kit_mod.body_max(L, p, None)
    print(f"\n=== {lang.upper()} ===")
    t = time.time()
    try:
        raw_ans, meta = kit_mod.ask_ai(ctx, p, L, None, bmax, use_cache=False)
    except LLMError as e:
        print(f"  The AI call failed: {e}")
        return False
    dt = time.time() - t
    print(f"  {meta['provider']} / {meta['model']}: {meta['calls']} call(s), {dt:.1f} s")
    if meta["fixed"]:
        print(f"  broke limits, sent back once to fix: {', '.join(meta['fixed'])}")
    k = L["kit"]
    ans = kit_mod.finalize(raw_ans.model_copy(deep=True), L, p, bmax)
    show("hooks", ans.hooks or [], k["hook_chars_max"], k["hook_words_max"])
    show("titles", ans.titles or [], L["youtube"]["title_max"])
    show("thumbnail texts", ans.thumbnail_texts or [], k["thumbnail_chars_max"], k["thumbnail_words_max"])
    show("description (before CTA / credit)", ans.description or "", bmax)
    print("\n  hashtags:")
    for plat, tags in kit_mod.platform_hashtags(ans.hashtags or {}, p, L).items():
        print(f"    {plat:10} {' '.join(tags)}")
    tags = tu.clean_tags(ans.tags or [], L["youtube"]["tags_max"], L["youtube"]["tags_total_max"])
    print(f"\n  tags ({tu.tags_length(tags)}/{L['youtube']['tags_total_max']}): {', '.join(tags)}")
    if lang == "hinglish":
        dev = [x for x in (ans.hooks or []) + (ans.titles or []) if kit_mod.DEVANAGARI.search(x)]
        print(f"\n  Devanagari left in hooks/titles: {'NONE (good)' if not dev else dev}")
    return True


def main():
    ap = argparse.ArgumentParser(description="One real Publish Kit call per sample (needs an AI key in .env)")
    ap.add_argument("--lang", choices=["en", "hinglish", "both"], default="both")
    ap.add_argument("--transcript", type=Path, help="a .txt file with your own clip's words (used for the chosen --lang)")
    ap.add_argument("--niche", default="gaming stream clips")
    a = ap.parse_args()
    try:
        prov = get_provider()
    except LLMError as e:
        sys.exit(f"LLM settings problem: {e}")
    if prov.name == "none":
        sys.exit("No AI provider is set. Put LLM_PROVIDER=anthropic (or openai / ollama) and LLM_API_KEY=... in .env "
                 "(see .env.example), then run this again.")
    print(f"Provider: {prov.name} · model: {prov.model or '(default)'} · paid: {prov.paid}")
    langs = ["en", "hinglish"] if a.lang == "both" else [a.lang]
    ok = True
    for lang in langs:
        text = a.transcript.read_text(encoding="utf-8") if a.transcript else SAMPLES[lang]
        ok = run(lang, text, a.niche) and ok
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
