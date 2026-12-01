"""
Publish Kit (app/publish/): AI suggestions for each clip, checked against config/platform_limits.json.

A FAKE AI provider answers with fixed JSON (no real API calls). Checked:
  - Pydantic validation of the answer, and every platform limit
  - too long -> one "fix these" call, then a clean cut at a word boundary; emoji count as 1
  - banned words, locked fields surviving "Regenerate all", one-field Regenerate
  - no provider -> basic suggestions from the transcript
  - the API (400s, batch job with progress, cost estimate)
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import main
from app.moments import llm
from app.publish import kit as kit_mod
from app.publish import textutil as tu
from app.publish.profile import Profile
from moments_fixture import make
from test_moments import upload, wait

SENTENCE = "oh my god no way bro the boss fight was insane he did the impossible jump".split()


def write_transcript(folder, duration=360.0):
    words = [{"text": SENTENCE[i % len(SENTENCE)], "start": round(i * 0.5, 2), "end": round(i * 0.5 + 0.35, 2),
              "prob": 0.9} for i in range(int(duration / 0.5))]
    (folder / "transcript.json").write_text(json.dumps(
        {"complete": True, "model": "small", "requested_language": "en", "language": "en", "duration": duration,
         "words": words}), encoding="utf-8")


GOOD = {
    "hooks": ["Did he really do that?", "This jump is ILLEGAL 😱", "Wait for the boss…", "Nobody saw this coming",
              "Watch his face"],
    "titles": ["He did the impossible jump in the boss fight", "Boss fight: no way bro", "The insane jump",
               "Oh my god, that boss fight", "Impossible jump, real reaction"],
    "description": "He tried the impossible jump in the middle of the boss fight – and the chat went crazy. "
                   "Watch the reaction when it actually works.",
    "hashtags": {"youtube": ["gaming", "bossfight", "clutch"], "instagram": ["gaming", "reels", "bossfight"],
                 "tiktok": ["gaming", "fyp", "clutch"], "facebook": ["gaming", "bossfight", "stream"]},
    "tags": ["boss fight", "impossible jump", "gaming clips", "stream highlights", "clutch"],
    "thumbnail_texts": ["NO WAY BRO", "IMPOSSIBLE JUMP", "HE DID IT"],
}


class FakeLLM:
    """Fixed JSON answers. Records every (system, user) it gets."""
    name, model, paid = "fake", "fake-1", False

    def __init__(self, answer=None, fix=None, field_answers=None):
        self.answer = answer if answer is not None else GOOD
        self.fix = fix                     # answer to "Some of your texts break the limits" (None = broken)
        self.field_answers = field_answers or {}
        self.calls = []

    def complete(self, system, user, timeout):
        self.calls.append(user)
        if "Some of your texts break the limits" in user:
            return json.dumps(self.fix) if self.fix is not None else "sorry, no"
        for key, ans in self.field_answers.items():
            if f'Return JSON with just the key "{key}"' in user:
                return json.dumps({key: ans})
        return self.answer if isinstance(self.answer, str) else json.dumps(self.answer)


@pytest.fixture
def fake(monkeypatch):
    def use(provider):
        monkeypatch.setattr(llm, "override", provider)
        return provider
    return use


@pytest.fixture(scope="module")
def client():
    return TestClient(main.app)


@pytest.fixture(scope="module")
def clip_ids(client, tmp_path_factory):
    """A source with a transcript and 2 accepted moments -> their ids (= clip ids)."""
    sid = upload(client, make(tmp_path_factory.mktemp("publish"))["path"])
    write_transcript(main.sources.folder(sid))
    r = client.post(f"/api/sources/{sid}/moments", content=json.dumps({"mode": "fast", "count": 5}))
    assert wait(client, r.json()["id"])["status"] == "done"
    ms = sorted(client.get(f"/api/sources/{sid}/moments").json()["moments"], key=lambda m: m["start"])[:2]
    for m in ms:
        client.patch(f"/api/sources/{sid}/moments/{m['id']}", content=json.dumps({"status": "accepted"}))
    return sid, [m["id"] for m in ms]


@pytest.fixture(autouse=True)
def fresh_profile():
    """Each test starts with the default channel profile."""
    import shutil
    main.PROFILE_FILE.unlink(missing_ok=True)
    for d in (main.config.STORAGE / "sources").glob("*/kits"):   # the test storage only (conftest.py)
        shutil.rmtree(d, ignore_errors=True)
    yield
    main.PROFILE_FILE.unlink(missing_ok=True)


def gen(client, cid, **body) -> dict:
    r = client.post(f"/api/clips/{cid}/publish-kit", content=json.dumps(body))
    assert r.status_code == 200, r.text
    j = wait(client, r.json()["id"])
    assert j["status"] == "done", j
    return j["result"]


def check_limits(k: dict):
    """Every limit from config/platform_limits.json holds in the kit and in the final texts."""
    L = kit_mod.limits()
    f = k["fields"]
    assert len(f["hook"]["options"]) == L["kit"]["hooks"]
    for h in f["hook"]["options"]:
        assert tu.count(h) <= L["kit"]["hook_chars_max"] and len(h.split()) <= L["kit"]["hook_words_max"], h
    assert len(f["title"]["options"]) == L["kit"]["titles"]
    assert all(tu.count(t) <= L["youtube"]["title_max"] for t in f["title"]["options"])
    assert tu.count(f["description"]["value"]) <= L["kit"]["description_max"]
    for t in f["thumbnail_text"]["options"]:
        assert 1 <= len(t.split()) <= L["kit"]["thumbnail_words_max"], t
    yt = k["platforms"]["youtube"]
    assert tu.count(yt["title"]) <= 100 and tu.count(yt["description"]) <= 5000
    assert tu.tags_length(yt["tags"]) <= 500 and len(yt["tags"]) <= 10
    assert "#shorts" in yt["hashtags"] and len(yt["hashtags"]) <= 15
    for plat in ("instagram", "tiktok", "facebook"):
        p = k["platforms"][plat]
        assert len(p["hashtags"]) <= L[plat]["hashtags_max"]
        assert tu.count(p["caption"]) <= L[plat]["caption_max"]


# ------------------------------------------------------------------ text helpers

@pytest.mark.parametrize("s, n", [("👍🏽", 1), ("👨‍👩‍👧", 1), ("🇮🇳", 1), ("🇮🇳🇺🇸", 2), ("1️⃣", 1), ("é", 1),
                                  ("क्ष", 1), ("नमस्ते", 3), ("no way 😱", 8), ("", 0)])
def test_characters_are_counted_as_seen(s, n):
    assert tu.count(s) == n


def test_cut_at_a_word_boundary():
    assert tu.cut("He did the impossible jump in the boss fight", 20) == "He did the impossible"[:20].rsplit(" ", 1)[0]
    assert tu.cut("Boss fight, no way bro", 12) == "Boss fight"           # no trailing comma
    assert tu.cut("😱😱😱 no way", 5) == "😱😱😱"                          # emoji = 1 each, never half an emoji
    assert tu.cut("Supercalifragilistic", 8) == "Supercal"               # one long word: cut inside it
    assert tu.cut("short", 40) == "short"
    s = "जीत " * 30
    assert tu.count(tu.cut(s, 25)) <= 25 and not tu.cut(s, 25).endswith(" ")


def test_banned_words_and_hashtags():
    assert tu.remove_banned("This is damn crazy, Damn!", ["damn"]) == "This is crazy!"
    assert tu.has_banned("Damnation", ["damn"]) is False                 # whole words only
    assert tu.clean_hashtags(["Gaming", "#No Way!", "#123", "gaming", "#बॉस"]) == ["#gaming", "#noway", "#बॉस"]
    assert tu.merge_hashtags(["#shorts", "#mine"], ["a", "b", "c", "d", "e"], 5) == ["#shorts", "#mine", "#a", "#b", "#c"]
    tags = tu.clean_tags([f"tag number {i}" for i in range(60)], 10, 500)
    assert len(tags) == 10 and tu.tags_length(tags) <= 500
    long = tu.clean_tags(["x" * 120] * 1 + [f"y{i}" * 30 for i in range(10)], 10, 500)
    assert tu.tags_length(long) <= 500


# ------------------------------------------------------------------ validation

@pytest.mark.parametrize("answer, word", [
    ("not json at all", "not JSON"),
    (json.dumps({"hooks": "one string", "titles": ["t"], "description": "d", "thumbnail_texts": ["a b"]}), "wrong fields"),
    (json.dumps({"hooks": ["a"], "titles": ["t"], "thumbnail_texts": ["a b"]}), "missing: description"),
    (json.dumps({**GOOD, "hashtags": {"myspace": ["x"]}}), "wrong fields"),
])
def test_bad_ai_answers_are_rejected(answer, word):
    with pytest.raises(llm.LLMError, match=word):
        kit_mod.parse_answer(answer, ("hooks", "titles", "description", "thumbnail_texts"))


def test_bad_answer_falls_back_to_basic(client, clip_ids, fake):
    fake(FakeLLM(answer="{broken"))
    k = gen(client, clip_ids[1][0], regenerate=True)
    assert k["basic"] is True and "could not be used" in k["note"]
    check_limits(k)


# ------------------------------------------------------------------ generation

def test_generate_with_fake_ai(client, clip_ids, fake):
    f = fake(FakeLLM())
    client.put("/api/profile", content=json.dumps({"channel_name": "ClipKing", "niche": "gaming stream clips",
                                                   "cta": "Follow for daily clips", "always_hashtags": ["#ClipKing"]}))
    sid, (cid, _) = clip_ids
    client.patch(f"/api/sources/{sid}", content=json.dumps({"streamer": "ProGamer", "source_link": "https://twitch.tv/progamer"}))
    k = gen(client, cid, regenerate=True)
    assert k["basic"] is False and k["note"] is None and k["provider"] == "fake"
    assert len(f.calls) == 1, "all limits held: no second call"
    # the prompt: transcript with timestamps, reason, profile, honesty rule
    assert "boss" in f.calls[0] and "[" in f.calls[0] and "ClipKing" in f.calls[0] and "gaming stream clips" in f.calls[0]
    assert "HONESTY RULE" in kit_mod.system_prompt(kit_mod.limits())
    fl = k["fields"]
    assert fl["title"]["value"] == GOOD["titles"][0] and fl["hook"]["options"] == GOOD["hooks"]
    d = fl["description"]["value"]
    assert d.startswith(GOOD["description"][:30]) and "Follow for daily clips" in d
    assert "🎥 Credit: ProGamer – https://twitch.tv/progamer" in d
    yt = k["platforms"]["youtube"]
    assert yt["hashtags"][:2] == ["#shorts", "#clipking"]
    assert k["platforms"]["instagram"]["hashtags"][0] == "#clipking"
    assert yt["text"].startswith("TITLE\n" + GOOD["titles"][0]) and "TAGS\nboss fight" in yt["text"]
    assert k["platforms"]["instagram"]["caption"].endswith(" ".join(k["platforms"]["instagram"]["hashtags"]))
    check_limits(k)
    # cached per clip: asking again (no regenerate) returns the saved kit, no new AI call
    n = len(f.calls)
    assert gen(client, cid)["fields"]["title"]["value"] == GOOD["titles"][0] and len(f.calls) == n


def test_too_long_is_fixed_once_then_cut(client, clip_ids, fake):
    long_hook = "This is a really long hook line that goes on and on forever"
    ans = {**GOOD, "hooks": [long_hook] + GOOD["hooks"][1:], "titles": ["T " * 80] + GOOD["titles"][1:],
           "thumbnail_texts": ["ONE TWO THREE FOUR FIVE SIX", "OK GO", "HE DID IT"]}
    f = fake(FakeLLM(ans, fix={"items": {"hooks.0": "Longest hook ever?"}}))
    k = gen(client, clip_ids[1][0], regenerate=True)
    assert len(f.calls) == 2 and "Some of your texts break the limits" in f.calls[1]
    assert '"hooks.0"' in f.calls[1] and '"titles.0"' in f.calls[1] and "max 8 words" in f.calls[1]
    fl = k["fields"]
    assert fl["hook"]["options"][0] == "Longest hook ever?"                     # the AI's fix
    assert tu.count(fl["title"]["options"][0]) <= 100                          # not fixed -> cut cleanly
    assert not fl["title"]["options"][0].endswith(" ")
    assert fl["thumbnail_text"]["options"][0] == "ONE TWO THREE FOUR"           # cut to 4 words
    assert sorted(k["fixed"]) == ["hooks.0", "thumbnail_texts.0", "titles.0"]
    check_limits(k)


def test_fix_call_fails_then_clean_cut(client, clip_ids, fake):
    ans = {**GOOD, "hooks": ["Wait wait wait he really did the jump again bro"] + GOOD["hooks"][1:]}
    fake(FakeLLM(ans, fix=None))                       # the fix call answers garbage
    k = gen(client, clip_ids[1][0], regenerate=True)
    h = k["fields"]["hook"]["options"][0]
    assert h == "Wait wait wait he really did the jump", h   # 8 words, then <= 40 characters at a word end
    check_limits(k)


def test_emoji_count_as_one(client, clip_ids, fake):
    hook = "No way 😱🔥😂🤯👀 " + "x" * 26        # 40 characters as seen, but ~50 UTF-16 units
    assert tu.count(hook) == 39 and len(hook.encode("utf-16-le")) // 2 > 40
    f = fake(FakeLLM({**GOOD, "hooks": [hook] + GOOD["hooks"][1:]}))
    k = gen(client, clip_ids[1][0], regenerate=True)
    assert k["fields"]["hook"]["options"][0] == hook and len(f.calls) == 1   # not "too long"


def test_banned_words_never_reach_the_kit(client, clip_ids, fake):
    client.put("/api/profile", content=json.dumps({"banned_words": ["insane", "boss"]}))
    ans = {**GOOD, "titles": ["An insane boss fight"] + GOOD["titles"][1:],
           "tags": ["insane clips", "boss", "gaming"], "hashtags": {**GOOD["hashtags"], "youtube": ["insane", "gaming"]}}
    f = fake(FakeLLM(ans, fix={"items": {}}))
    k = gen(client, clip_ids[1][0], regenerate=True)
    assert "Never use these words: insane, boss" in f.calls[0]
    text = json.dumps(k["fields"], ensure_ascii=False).lower() + json.dumps(k["platforms"], ensure_ascii=False).lower()
    # whole words only: "#bossfight" is another word and may stay
    assert "insane" not in text and '"#boss"' not in text and '"boss"' not in text and " boss " not in text
    assert "#bossfight" in text


# ------------------------------------------------------------------ edits + locks

def test_locked_fields_survive_regenerate_all(client, clip_ids, fake):
    cid = clip_ids[1][1]
    fake(FakeLLM())
    gen(client, cid, regenerate=True)
    r = client.patch(f"/api/clips/{cid}/publish-kit", content=json.dumps(
        {"fields": {"title": {"value": "My own title 🔥"}, "hook": {"chosen": 2}}}))
    assert r.status_code == 200, r.text
    k = r.json()
    assert k["fields"]["title"]["locked"] and k["fields"]["hook"]["locked"]
    assert k["fields"]["hook"]["value"] == GOOD["hooks"][2] and k["platforms"]["youtube"]["title"] == "My own title 🔥"
    other = {**GOOD, "titles": ["Brand new " + t for t in GOOD["titles"]], "hooks": ["New " + h for h in GOOD["hooks"]],
             "tags": ["new tag", "more", "and more", "fourth", "fifth"]}
    fake(FakeLLM(other))
    k = gen(client, cid, regenerate=True)
    assert k["fields"]["title"]["value"] == "My own title 🔥" and k["fields"]["title"]["locked"]
    assert k["fields"]["hook"]["value"] == GOOD["hooks"][2]
    assert k["fields"]["tags"]["value"][0] == "new tag"                       # not locked -> new


def test_regenerate_one_field(client, clip_ids, fake):
    cid = clip_ids[1][1]
    fake(FakeLLM())
    gen(client, cid, regenerate=True)
    client.patch(f"/api/clips/{cid}/publish-kit", content=json.dumps({"fields": {"thumbnail_text": {"value": "MINE"}}}))
    f = fake(FakeLLM(field_answers={"thumbnail_texts": ["TOTALLY NEW ONE", "SECOND NEW", "THIRD ONE"]}))
    r = client.post(f"/api/clips/{cid}/publish-kit/regenerate", content=json.dumps({"field": "thumbnail_text"}))
    k = wait(client, r.json()["id"])["result"]
    assert k["fields"]["thumbnail_text"]["options"][0] == "TOTALLY NEW ONE" and not k["fields"]["thumbnail_text"]["locked"]
    assert 'Give NEW, different suggestions for "thumbnail_texts" only' in f.calls[0]
    assert k["fields"]["title"]["value"] == GOOD["titles"][0]                # other fields untouched


def test_platform_limits_on_user_edits(client, clip_ids, fake):
    cid = clip_ids[1][1]
    fake(FakeLLM())
    gen(client, cid, regenerate=True)
    long_title = "Unbelievable " * 12
    edit = {"title": {"value": long_title},
            "tags": {"value": [f"a fairly long youtube tag number {i}" for i in range(40)]},
            "hashtags": {"value": {"youtube": [f"tag{i}" for i in range(30)], "instagram": [f"ig{i}" for i in range(12)],
                                   "tiktok": ["one"], "facebook": []}},
            "description": {"value": "x " * 3000}}
    k = client.patch(f"/api/clips/{cid}/publish-kit", content=json.dumps({"fields": edit})).json()
    yt, ig = k["platforms"]["youtube"], k["platforms"]["instagram"]
    assert tu.count(yt["title"]) <= 100 and any("title was cut" in w for w in yt["warnings"])
    assert tu.tags_length(yt["tags"]) <= 500 and len(yt["tags"]) <= 10
    assert len(yt["hashtags"]) == 15 and yt["hashtags"][0] == "#shorts"
    assert any("Only 15 hashtags" in w for w in yt["warnings"])
    assert len(ig["hashtags"]) == 5 and tu.count(ig["caption"]) <= 2200
    assert tu.count(yt["description"]) <= 5000
    # Shorts shows only 40 characters: a warning, not a cut
    k = client.patch(f"/api/clips/{cid}/publish-kit", content=json.dumps(
        {"fields": {"title": {"value": "A title that is longer than forty characters for sure"}}})).json()
    assert any("first 40 characters" in w for w in k["platforms"]["youtube"]["warnings"])


def test_no_provider_gives_basic_suggestions(client, clip_ids, monkeypatch):
    monkeypatch.setattr(llm, "override", None)        # LLM_PROVIDER=none in the tests
    k = gen(client, clip_ids[1][0], regenerate=True)
    assert k["basic"] is True and k["note"] == kit_mod.BASIC_NOTE
    words = " ".join(k["fields"]["title"]["options"]).lower()
    assert sum(w in words for w in ("boss", "god", "fight", "insane", "jump", "impossible")) >= 2   # the clip's own words
    assert any(h.startswith("#") for h in k["platforms"]["youtube"]["hashtags"][1:])
    check_limits(k)


# ------------------------------------------------------------------ API

@pytest.mark.parametrize("body, word", [
    ({"fields": {"color": {"value": "x"}}}, "color"),
    ({"fields": {"hook": {"chosen": 9}}}, "no option 10"),
    ({"fields": {"title": {"value": 5}}}, "must be text"),
    ({"fields": {"tags": {"value": "a,b"}}}, "list"),
    ({"fields": {"hashtags": {"value": {"myspace": []}}}}, "platforms"),
    ({"fields": {"description": {"chosen": 0}}}, "no options"),
    ({"fields": {"title": {"value": "x", "extra": 1}}}, "extra"),
])
def test_bad_patch_is_400(client, clip_ids, fake, body, word):
    cid = clip_ids[1][0]
    fake(FakeLLM())
    gen(client, cid)
    r = client.patch(f"/api/clips/{cid}/publish-kit", content=json.dumps(body))
    assert r.status_code == 400 and word.lower() in r.json()["detail"].lower(), r.text


def test_profile_and_credit_validation(client, clip_ids):
    r = client.put("/api/profile", content=json.dumps({"credit_template": "By {author}"}))
    assert r.status_code == 400 and "unknown placeholder {author}" in r.json()["detail"]
    assert client.put("/api/profile", content=json.dumps({"tone": "angry"})).status_code == 400
    assert client.put("/api/profile", content=json.dumps({"language": "hinglish", "tone": "funny"})).json()["tone"] == "funny"
    assert client.get("/api/profile").json()["language"] == "hinglish"
    sid = clip_ids[0]
    r = client.patch(f"/api/sources/{sid}", content=json.dumps({"source_link": "javascript:alert(1)"}))
    assert r.status_code == 400 and "http" in r.json()["detail"]
    assert client.get(f"/api/sources/{sid}").json()["streamer"] is not None


def test_unknown_clips_and_requests(client, clip_ids):
    assert client.get("/api/clips/000000000000/publish-kit").status_code == 404
    assert client.get("/api/clips/../x/publish-kit").status_code == 404
    assert client.post(f"/api/clips/{clip_ids[1][0]}/publish-kit",
                       content=json.dumps({"start": 10})).status_code == 400
    assert client.post(f"/api/clips/{clip_ids[1][0]}/publish-kit/regenerate",
                       content=json.dumps({"field": "colour"})).status_code == 400
    r = client.post(f"/api/sources/{clip_ids[0]}/publish-kit/batch", content=json.dumps({"clip_ids": ["nope"]}))
    assert r.status_code == 400


def test_batch_with_progress_and_estimate(client, clip_ids, fake):
    f = fake(FakeLLM())
    sid, ids = clip_ids
    est = client.get("/api/publish-kit/estimate?clips=2&seconds=55").json()
    assert est["clips"] == 2 and est["input_tokens"] > 1000 and est["output_tokens"] == 1400
    r = client.post(f"/api/sources/{sid}/publish-kit/batch", content=json.dumps({"clip_ids": ids, "regenerate": True}))
    j = wait(client, r.json()["id"])
    assert j["status"] == "done" and j["progress"] == 100
    assert [d["clip_id"] for d in j["result"]["done"]] == ids and not j["result"]["failed"]
    assert len(f.calls) == 2                                       # one call per clip
    for cid in ids:
        check_limits(client.get(f"/api/clips/{cid}/publish-kit").json())


# ------------------------------------------------------------------ the hook in the exported video

def test_export_shows_the_hook_only_in_the_first_3_seconds(tmp_path):
    """A hook text as the browser sends it (Hook style, pop-in, from = clip start, to = start + 3 s)."""
    from app.render import make_clip
    from app.render.spec import RenderSpec
    from conftest import ffmpeg, grab_frame
    src = tmp_path / "black.mp4"
    ffmpeg("-f", "lavfi", "-i", "color=black:s=1280x720:r=25:d=9", "-c:v", "libx264", "-preset", "ultrafast",
           "-pix_fmt", "yuv420p", str(src))
    start = 2.0
    hook = {"type": "text", "lines": ["NO WAY BRO"], "font": "montserrat-900", "size": 90, "color": "#00ff00",
            "outline_color": "#000000", "outline_width": 9, "x": 0.1, "y": 0.4, "w": 0.8, "h": 0.1,
            "anim_in": "pop", "from": start, "to": start + 3}
    spec = RenderSpec.model_validate_json(json.dumps({"source_id": "a" * 32, "start": start, "end": 8,
                                                      "output": {"format": "landscape"}, "texts": [hook]}))
    out = tmp_path / "hook.mp4"
    make_clip(str(src), str(out), spec.to_options(str))
    green = lambda t: sum(1 for p in grab_frame(out, t, tmp_path / f"{t}.png").get_flattened_data()  # noqa: E731
                          if p[1] > 150 and p[0] < 100)
    assert green(1.0) > 2000 and green(2.5) > 2000     # clip time 1 s and 2.5 s: the hook is there
    assert green(3.6) == 0 and green(5.0) == 0         # after the first 3 s: gone


def test_hinglish_must_be_roman_letters(client, clip_ids, fake):
    client.put("/api/profile", content=json.dumps({"language": "hinglish"}))
    ans = {**GOOD, "hooks": ["भाई ने क्या किया?"] + GOOD["hooks"][1:], "titles": ["Bhai ne kya kiya", "बॉस फाइट"] + GOOD["titles"][2:],
           "description": "भाई ने बॉस फाइट में कमाल कर दिया",
           "hashtags": {**GOOD["hashtags"], "youtube": ["#बॉस", "#gaming"]}}
    f = fake(FakeLLM(ans, fix={"items": {"hooks.0": "Bhai ne kya kiya?"}}))
    k = gen(client, clip_ids[1][0], regenerate=True)
    assert "Hinglish" in f.calls[0] and "Roman" in f.calls[0]
    assert "Roman (Latin) letters" in f.calls[1] and '"titles.1"' in f.calls[1] and '"description"' in f.calls[1]
    assert k["fields"]["hook"]["options"][0] == "Bhai ne kya kiya?"                       # fixed by the AI
    text = json.dumps(k["fields"], ensure_ascii=False) + json.dumps(k["platforms"], ensure_ascii=False)
    assert not any("ऀ" <= ch <= "ॿ" for ch in text)                             # none left anywhere
    assert len(k["fields"]["title"]["options"]) == 5                                     # dropped ones refilled
    check_limits(k)


def test_prompt_asks_for_specific_titles():
    assert "BE SPECIFIC" in kit_mod.system_prompt(kit_mod.limits())
