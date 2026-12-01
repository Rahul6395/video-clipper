// Clips (Auto Clips, Part B): every ACCEPTED moment is a clip with its own look.
//
// In the project:
//   p.moments.items[id] = {status, start, end}      the times (one copy: the moment's)
//   p.clips = {active, hook, items: {id: {look}}}
//   look = format, layout, framing, logo, frame, audio, layers, texts, captions (LOOK_KEYS)
//
// The ACTIVE clip's look is the normal top-level project (p.layout, p.texts, p.start…), so every
// Adjust tab keeps working unchanged. Switching clips saves the top level into the old clip and
// loads the new one. normalize() runs after every store change and keeps things in step:
//   - changing p.start / p.end changes the active moment (and the other way round)
//   - a newly accepted moment becomes a clip, an un-accepted one leaves
//   - captions that came from the cached transcript follow the new times
// All of that is part of the same undo step as the change that caused it.

import { groupWords } from './captions-core.js';
import { PRESETS as CAP_PRESETS, newCaptions } from './captions-view.js';
import { LAYOUTS, slotRects } from './layouts.js';
import { outSize } from './preview.js';
import { FONTS, isDevanagari, textBox } from './text.js';
import { BASE as TEXT_BASE } from './steps/texts.js';

export const LOOK_KEYS = ['output', 'reframe', 'layout', 'noFacecam', 'frame', 'logo', 'mute', 'layers', 'texts',
                          'captions', 'nextLayerId'];

// Things the server knows and the project does not (not undoable, filled in by moments-ai.js,
// publish-kit.js and main.js):
//   moments    id -> {title, hook}   (from moments.json)
//   transcript {language, model, words} or null   (the cached whole-video transcript)
//   kitHooks   id -> the hook picked in the clip's Publish Kit
//   video      {width, height} of the source (to place the hook text)
export const info = { moments: new Map(), transcript: null, kitHooks: new Map(), video: null };

const clone = (x) => (x === undefined ? undefined : structuredClone(x));

/** Ids of the accepted moments, in time order = the clip numbers 1, 2, 3… */
export function clipIds(p) {
  const items = p?.moments?.items || {};
  return Object.entries(items).filter(([, m]) => m.status === 'accepted')
    .sort((a, b) => a[1].start - b[1].start || (a[0] < b[0] ? -1 : 1)).map(([id]) => id);
}
export const hasClips = (p) => clipIds(p).length > 0;
export const clipTimes = (p, id) => p.moments.items[id];
export function clipTitle(id) {
  const m = info.moments.get(id);
  return m?.title || '';
}

export function extractLook(p) {
  const look = {};
  for (const k of LOOK_KEYS) look[k] = clone(p[k]);
  return look;
}
function applyLook(p, look) {
  for (const k of LOOK_KEYS) {
    if (look[k] === undefined) delete p[k];
    else p[k] = clone(look[k]);
  }
}
/** The look of a clip (the active one lives at the top level). */
export function lookOf(p, id) {
  return id === p.clips?.active ? extractLook(p) : p.clips?.items?.[id]?.look;
}
/** A full project for one clip – what buildSpec() needs. */
export function projectFor(p, id) {
  const m = p.moments.items[id];
  return { ...p, ...clone(lookOf(p, id)), start: m.start, end: m.end };
}

/* ---------------- times ---------------- */
// Layers and texts with their own from / to (source seconds) move with the clip, and stay inside it.
function shiftTimes(look, delta, a, b) {
  for (const x of [...(look.layers || []), ...(look.texts || [])]) {
    if (x.from == null && x.to == null) continue;
    if (x.role === 'hook') { hookTimes(x, a, b); continue; }   // the hook keeps "first 3 s" / "whole clip"
    let f = x.from == null ? null : x.from + delta, t = x.to == null ? null : x.to + delta;
    if (f != null) f = Math.min(Math.max(f, a), b);
    if (t != null) t = Math.min(Math.max(t, a), b);
    if (f != null && t != null && t - f < 0.1) { f = null; t = null; }   // fell outside the clip: whole clip
    x.from = f; x.to = t;
  }
}

/* ---------------- captions from the cached transcript ---------------- */
function transcriptWords(a, b) {
  const tr = info.transcript;
  return tr ? tr.words.filter((w) => w.end > a && w.start < b).map((w) => ({ ...w })) : [];
}

/**
 * Captions for a clip at [a, b], styled like tpl (the template clip's captions).
 * With a transcript: its words in the range, grouped with tpl's settings. No transcript: the
 * style only (words of another clip never belong to this one).
 */
export function clipCaptions(tpl, a, b) {
  const tr = info.transcript;
  if (!tr && !tpl) return undefined;
  const c = tpl ? clone(tpl) : newCaptions();
  c.words = transcriptWords(a, b);
  c.chunks = groupWords(c.words, c.settings);
  c.language = tr ? tr.language : null;
  c.model = tr ? tr.model : null;
  c.fromTranscript = !!tr;
  if (tr?.language === 'hi' && !FONTS[c.style.font]?.scripts?.includes('devanagari')) {
    Object.assign(c.style, CAP_PRESETS.hindi_bold.style); c.style.preset = 'hindi_bold';   // Hindi needs its font
  }
  return c;
}

/**
 * The clip's times changed from [oa, ob] to [na, nb]: keep the caption lines (and your edits)
 * that are still inside, and add transcript words for the new parts at the edges.
 */
export function followTimes(c, oa, ob, na, nb) {
  if (!c?.fromTranscript || !info.transcript) return;
  const inside = (x) => x.end > na && x.start < nb;
  const fresh = transcriptWords(na, nb).filter((w) => w.start >= ob || w.end <= oa);
  const before = fresh.filter((w) => w.end <= oa), after = fresh.filter((w) => w.start >= ob);
  const byStart = (x, y) => x.start - y.start;
  c.words = [...c.words.filter(inside), ...fresh].sort(byStart);
  c.chunks = [...c.chunks.filter(inside), ...groupWords(before, c.settings), ...groupWords(after, c.settings)].sort(byStart);
}

/* ---------------- the hook text ---------------- */
// A big hook line at the start of the clip (Publish Kit hooks, or the moment's AI hook).
// hookSecs = 3: visible for the first 3 s · null: the whole clip.
export const HOOK_SECONDS = 3;
export const HOOK_STYLE = {
  name: 'Hook', font: 'montserrat-900', size: 80, color: '#ffffff', uppercase: true,
  outline_color: '#000000', outline_width: 9, shadowOn: true, shadow_color: '#000000', shadow_opacity: 0.55,
  shadow_distance: 6, boxOn: false, align: 'center', line_height: 1.05, max_width: 0.9, ax: 0.5,
  anim_in: 'pop', anim_out: 'none', hookSecs: HOOK_SECONDS,
};
export const isHook = (t) => t.role === 'hook';

export function hookLine(id) {
  const m = info.moments.get(id);
  return (info.kitHooks.get(id) || m?.hook || m?.title || 'Wait for it…').trim();
}

/** from / to for the hook: the clip start + hookSecs, or the whole clip. */
export function hookTimes(t, a, b) {
  if (t.hookSecs) { t.from = a; t.to = Math.min(b, a + t.hookSecs); } else { t.from = null; t.to = null; }
}

/**
 * Where the hook goes: on a facecam + game layout, centred on the line between the two bands
 * (like popular reaction clips); on other layouts at the top.
 */
export function hookY(t, look) {
  const v = info.video;
  if (!v) return 0.08;
  const [W, H] = outSize(look.output.format, v.width, v.height);
  const h = textBox(t, W, H).h;
  const lay = look.layout && LAYOUTS[look.layout.id];
  if (lay) {
    const rects = slotRects(look.layout, W, H).filter((r) => !r.pip);
    const cam = rects.find((r) => r.kind === 'facecam'), game = rects.find((r) => r.kind === 'game');
    if (cam && game) {
      const line = cam.y + cam.h === game.y ? game.y : game.y + game.h === cam.y ? cam.y : null;
      if (line != null) return Math.min(1 - h, Math.max(0, line / H - h / 2));
    }
  }
  return 0.08;
}

/** A new hook text: the style (+ place + timing) of styleFrom, or the default Hook style placed for this look. */
function newHookText(look, text, styleFrom, a, b, copyPlace = false) {
  const id = look.nextLayerId ?? 1;
  look.nextLayerId = id + 1;
  const t = styleFrom ? { ...clone(styleFrom), id, text } : { ...TEXT_BASE, ...HOOK_STYLE, id, text };
  t.role = 'hook'; t.visible = true; t.name = 'Hook';
  if (isDevanagari(text) && !FONTS[t.font]?.scripts?.includes('devanagari')) t.font = 'noto-devanagari-700';
  // placedY = where we put it. While y === placedY the user has not moved it, so it may follow
  // the layout (and its new height); once dragged, it stays where the user put it.
  if (!copyPlace && (!styleFrom || styleFrom.y === styleFrom.placedY)) { t.y = hookY(t, look); t.placedY = t.y; }
  hookTimes(t, a, b);
  return t;
}
const layoutSig = (d) => JSON.stringify([d.output?.format, d.layout?.id, d.layout?.split, d.layout?.swap]);
/** Put this clip's hook text in the look (replacing an old one), or take it out. */
function setHookText(look, on, text, styleFrom, a, b, keepText = true, copyPlace = false) {
  look.texts ||= [];
  const old = look.texts.find(isHook);
  look.texts = look.texts.filter((t) => !isHook(t));
  if (on) look.texts.push(newHookText(look, keepText && old ? old.text : text, styleFrom || old, a, b, copyPlace));
}
/** The active clip (top level) as a look-like object, so the helpers above work on it too. */
function topLook(d) {
  return { texts: d.texts, nextLayerId: d.nextLayerId, output: d.output, layout: d.layout };
}
function putTop(d, look) { d.texts = look.texts; d.nextLayerId = look.nextLayerId; }

/* ---------------- making / switching clips ---------------- */
function newLook(d, id) {
  const m = d.moments.items[id];
  const look = extractLook(d);   // the template = the look on screen now
  shiftTimes(look, m.start - d.start, m.start, m.end);
  look.captions = clipCaptions(look.captions, m.start, m.end);
  look.texts = (look.texts || []).filter((t) => !isHook(t));
  if (d.clips.hook) setHookText(look, true, hookLine(id), (d.texts || []).find(isHook), m.start, m.end);
  return look;
}

/** Make clip id the one on screen (inside a store.set). */
export function activate(d, id) {
  const C = d.clips;
  if (!C?.items[id] || C.active === id) return;
  if (C.active && C.items[C.active]) C.items[C.active].look = extractLook(d);
  applyLook(d, C.items[id].look);
  const m = d.moments.items[id];
  d.start = m.start; d.end = m.end;
  C.active = id;
}

/** Store hook: runs after every change (see the top of this file). */
export function normalize(d, prev) {
  if (!d?.moments) return;
  const ids = clipIds(d);
  if (!ids.length && !d.clips) return;
  const C = d.clips ||= { active: null, hook: false, items: {} };

  // 1. times: the active clip = p.start / p.end
  const a = C.active, it = a && d.moments.items[a];
  if (it && prev?.clips?.active === a) {
    const pit = prev.moments?.items?.[a];
    const itemMoved = pit && (pit.start !== it.start || pit.end !== it.end);
    if (itemMoved) { d.start = it.start; d.end = it.end; }
    else if (prev.start !== d.start || prev.end !== d.end) { it.start = d.start; it.end = d.end; }
  }
  // captions follow every clip whose times changed
  for (const id of ids) {
    const was = prev?.moments?.items?.[id], now = d.moments.items[id];
    if (!was || !C.items[id] || (was.start === now.start && was.end === now.end)) continue;
    followTimes(id === C.active ? d.captions : C.items[id].look.captions, was.start, was.end, now.start, now.end);
    for (const t of (id === C.active ? d.texts : C.items[id].look.texts) || []) if (isHook(t)) hookTimes(t, now.start, now.end);
  }

  // a hook that was not moved by hand follows a new layout (e.g. onto the line between the bands)
  if (prev && layoutSig(prev) !== layoutSig(d)) {
    for (const t of d.texts || []) {
      if (isHook(t) && t.y === t.placedY) { t.y = hookY(t, topLook(d)); t.placedY = t.y; }
    }
  }

  // 2. which clips exist
  const want = new Set(ids);
  for (const id of Object.keys(C.items)) {
    if (want.has(id)) continue;
    delete C.items[id];
    if (C.active === id) C.active = null;   // its look stays on screen until another clip is opened
  }
  for (const id of ids) if (!C.items[id]) C.items[id] = { look: newLook(d, id) };
  if (C.open) {   // "open this clip" (Accept in Moments)
    if (C.items[C.open]) activate(d, C.open);
    delete C.open;
  }
  if (!C.active && ids.length) {
    const m = d.moments.items, t = d.start;
    const next = ids.reduce((best, id) => (Math.abs(m[id].start - t) < Math.abs(m[best].start - t) ? id : best), ids[0]);
    C.items[next].look = C.items[next].look || extractLook(d);
    applyLook(d, C.items[next].look);
    d.start = m[next].start; d.end = m[next].end;
    C.active = next;
  }
}

/* ---------------- actions (each one undo step) ---------------- */
export function switchTo(app, id) {
  if (app.project.clips?.active === id) return;
  app.store.set((d) => activate(d, id));
}

/**
 * "Apply to all clips": the active clip's look goes to every clip. Each clip keeps its own
 * times, its own caption words and its own hook text; only the style is copied.
 */
export function applyToAll(app) {
  app.store.set((d) => {
    const C = d.clips, src = extractLook(d), hookStyle = (d.texts || []).find(isHook);
    for (const id of clipIds(d)) {
      if (id === C.active) continue;
      const m = d.moments.items[id], old = C.items[id].look;
      const look = clone(src);
      shiftTimes(look, m.start - d.start, m.start, m.end);
      // captions: the style + settings from the active clip, the words from this clip
      if (src.captions) {
        const own = old.captions?.words?.length ? old.captions : clipCaptions(src.captions, m.start, m.end);
        look.captions = { ...clone(src.captions), words: clone(own.words), chunks: clone(own.chunks), language: own.language,
                          model: own.model, fromTranscript: !!own.fromTranscript };
      }
      // hook: the style + place from the active clip, the text from this clip
      look.texts = (look.texts || []).filter((t) => !isHook(t));
      if (hookStyle) {
        const ownText = (old.texts || []).find(isHook)?.text ?? hookLine(id);
        const t = { ...clone(hookStyle), text: ownText };
        hookTimes(t, m.start, m.end);
        look.texts.push(t);
      }
      C.items[id].look = look;
    }
  });
}

/** The "AI hook as a text" toggle: a hook text in every clip, or none. */
export function setHook(app, on) {
  app.store.set((d) => {
    const C = d.clips; if (!C) return;
    C.hook = on;
    const style = (d.texts || []).find(isHook);
    for (const id of clipIds(d)) {
      const m = d.moments.items[id];
      if (id === C.active) {
        const look = topLook(d);
        setHookText(look, on, hookLine(id), style, m.start, m.end);
        putTop(d, look);
      } else setHookText(C.items[id].look, on, hookLine(id), style, m.start, m.end);
    }
  });
}

/** A hook chip was clicked: the open clip's hook text becomes this text (added if missing). */
export function setVideoHook(app, text) {
  app.store.set((d) => {
    const look = topLook(d), old = (d.texts || []).find(isHook);
    setHookText(look, true, text, old, d.start, d.end, false);
    putTop(d, look);
  });
}

/** "First 3 s" / "Whole clip" for the open clip's hook. */
export function setHookTiming(app, secs) {
  app.store.set((d) => {
    const t = (d.texts || []).find(isHook);
    if (t) { t.hookSecs = secs; hookTimes(t, d.start, d.end); }
  });
}

/** "Apply hook style to all clips": style, place and timing of the open clip's hook; each keeps its text. */
export function applyHookStyle(app) {
  app.store.set((d) => {
    const C = d.clips, style = (d.texts || []).find(isHook);
    if (!C || !style) return;
    for (const id of clipIds(d)) {
      if (id === C.active) continue;
      const m = d.moments.items[id], look = C.items[id].look;
      setHookText(look, true, hookLine(id), style, m.start, m.end, true, true);   // same place as this clip's
    }
  });
}

/** The transcript arrived: clips without caption words get them (no undo step). */
export function fillCaptions(app) {
  if (!info.transcript || !app.project?.clips) return;
  app.store.set((d) => {
    for (const id of clipIds(d)) {
      const m = d.moments.items[id];
      if (id === d.clips.active) { if (!d.captions?.words?.length) d.captions = clipCaptions(d.captions, m.start, m.end); }
      else {
        const look = d.clips.items[id]?.look;
        if (look && !look.captions?.words?.length) look.captions = clipCaptions(look.captions, m.start, m.end);
      }
    }
  }, { history: false });
}
