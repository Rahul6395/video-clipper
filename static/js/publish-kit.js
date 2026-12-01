// Publish Kit in the browser: load / generate / edit the kit of one clip (titles, hooks, description,
// hashtags, tags, thumbnail texts). The kit lives on the server (it needs the AI key), not in the
// project, so it has no undo; every edit is saved with PATCH right away.
//
// Used by the Publish step (steps/publish.js) and the Hook chips in Adjust → Text (steps/hook.js).

import { api } from './api.js';
import { info, projectFor } from './clips.js';
import { toast } from './ui.js';

export const K = {
  kits: new Map(),       // clip id -> kit (with .platforms and .limits from the server)
  missing: new Set(),    // clip ids that have no kit yet (GET was 404)
  loading: new Set(),
  jobs: new Map(),       // clip id -> {progress, message, what} while the server works on it
};
const listeners = new Set();
export const onChange = (fn) => listeners.add(fn);
const changed = () => listeners.forEach((fn) => fn());

/** Characters as people see them (an emoji = 1), like the server's textutil.count(). */
const seg = typeof Intl !== 'undefined' && Intl.Segmenter ? new Intl.Segmenter(undefined, { granularity: 'grapheme' }) : null;
export function chars(s) {
  if (!s) return 0;
  if (seg) { let n = 0; for (const _ of seg.segment(s)) n++; return n; }   // eslint-disable-line no-unused-vars
  return [...s].length;
}

function remember(kit) {
  K.kits.set(kit.clip_id, kit);
  K.missing.delete(kit.clip_id);
  if (kit.fields?.hook?.value) info.kitHooks.set(kit.clip_id, kit.fields.hook.value);
  changed();
  return kit;
}

export async function load(cid, force = false) {
  if (!cid || K.loading.has(cid) || (!force && (K.kits.has(cid) || K.missing.has(cid)))) return K.kits.get(cid);
  K.loading.add(cid);
  try {
    return remember(await api.kit(cid));
  } catch (e) {
    if (e.status === 404) { K.missing.add(cid); changed(); } else toast(`Publish kit: ${e.message}`, 'err');
    return null;
  } finally { K.loading.delete(cid); }
}

/** The clip's current times (and its caption words when the video has no cached transcript). */
export function clipBody(app, cid) {
  const p = app.project, m = p.moments.items[cid];
  const body = { start: +m.start.toFixed(3), end: +m.end.toFixed(3) };
  if (!info.transcript) {
    const words = projectFor(p, cid).captions?.words || [];
    if (words.length) body.words = words.slice(0, 3000).map((w) => ({ text: String(w.text).slice(0, 100), start: w.start, end: w.end }));
  }
  return body;
}

async function waitJob(cid, id, what) {
  for (;;) {
    const j = await api.job(id);
    if (j.status === 'done') return j.result;
    if (j.status === 'error') throw new Error(j.error || 'failed');
    K.jobs.set(cid, { progress: j.progress, message: j.message || 'Working…', what });
    changed();
    await new Promise((r) => setTimeout(r, 500));
  }
}

/** Make the kit (or, with regenerate, new suggestions for every field that is not locked). */
export async function generate(app, cid, regenerate = false) {
  if (K.jobs.has(cid)) return null;
  K.jobs.set(cid, { progress: 0, message: 'Asking the AI…', what: 'all' });
  changed();
  try {
    const { id } = await api.genKit(cid, { ...clipBody(app, cid), regenerate });
    return remember(await waitJob(cid, id, 'all'));
  } catch (e) {
    toast(`Publish kit: ${e.message}`, 'err', 6000);
    return null;
  } finally { K.jobs.delete(cid); changed(); }
}

/** New suggestions for one field. */
export async function regenerate(app, cid, field) {
  if (K.jobs.has(cid)) return null;
  K.jobs.set(cid, { progress: 0, message: 'New suggestions…', what: field });
  changed();
  try {
    const { id } = await api.regenKit(cid, { ...clipBody(app, cid), field });
    return remember(await waitJob(cid, id, field));
  } catch (e) {
    toast(`Regenerate: ${e.message}`, 'err', 6000);
    return null;
  } finally { K.jobs.delete(cid); changed(); }
}

/** Save edits: {title: {value}, hook: {chosen: 2}, …}. Returns the kit with new platform texts. */
export async function edit(cid, fields) {
  try {
    return remember(await api.patchKit(cid, fields));
  } catch (e) {
    toast(e.message, 'err', 6000);
    return null;
  }
}

/** Copy text to the clipboard (with a fallback for pages that may not use the clipboard API). */
export async function copy(text, label = 'Text') {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const ta = document.createElement('textarea');
    ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); } finally { ta.remove(); }
  }
  document.body.dataset.copied = text;   // the tests read this
  toast(`${label} copied`, 'ok', 1200);
}
