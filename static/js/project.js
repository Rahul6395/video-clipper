// The project = everything the user edits. It is plain JSON (no File / Image objects),
// so it can be cloned for undo, saved to localStorage and sent to the server.
//
// Things that must NOT be undone (upload progress, video info, current step) live in
// `session` in main.js instead.

import { LAYOUTS, LAYOUT_DATA } from './layouts.js';
import { captionsSpec } from './captions-view.js';
import { textSpec } from './text.js';
import { r4 } from './ui.js';

export let CFG = null;   // /api/config (constants.json) – the same numbers the server uses
export function setConfig(c) { CFG = c; }

export function newProject(source, duration) {
  const d = CFG.defaults;
  return {
    version: 1,
    source,                 // {filename, size, lastModified} – which local file this project is for
    start: 0,
    // default clip: the whole video if it is short, else the first 30 s
    end: duration ? (duration <= 60 ? duration : 30) : 0,
    output: { format: d.format, quality: d.quality },
    reframe: { mode: d.mode, crop_pos: d.crop_pos },   // old projects; new ones use `layout`
    layout: newLayout(),
    noFacecam: false,       // the user said "No camera": facecam layouts are switched off
    frame: null,            // {asset_id, name}
    logo: null,             // {asset_id, name, pos, size, opacity}
    mute: false,
    layers: [],             // bottom -> top (hide areas, shapes, images, emoji stickers)
    texts: [],              // text blocks, drawn above everything (see text.js)
    nextLayerId: 1,
  };
}

/** A layout as kept in the project. regions: slot -> {x, y, w, h} on the source (missing = centred crop). */
// Defaults come from layouts.json (/api/layouts), the same file the server uses.
export function newLayout(id = 'full') {
  const dv = LAYOUT_DATA.divider, pip = LAYOUTS.facecam_pip.pip;
  // fit: "Fit band to webcam" (on for new layouts; old projects have no fit -> off, they render as before)
  return { id, split: null, regions: {}, background: null, swap: false, blurOverlap: false, fit: true,
           divider: { on: dv.default_on, color: dv.default_color, width: dv.default_width },
           pip: { corner: pip.corner, size: pip.size, shape: pip.shape } };
}

export function framingDefaults(p) {
  const d = CFG.defaults;
  p.output.format = d.format;
  p.reframe = { mode: d.mode, crop_pos: d.crop_pos };
  p.layout = newLayout();
  p.frame = null; p.logo = null; p.mute = false;
}

/** Does the layout have a facecam slot AND a game slot? (needed for the overlap blur) */
export const hasCamAndGame = (lay) => lay.slots.some((s) => s.kind === 'facecam') && lay.slots.some((s) => s.kind === 'game');

/** The "layout" part of the RenderSpec. */
function layoutSpec(L) {
  const lay = LAYOUTS[L.id];
  const names = new Set(lay.slots.map((s) => s.name));
  const slots = {};
  for (const [name, r] of Object.entries(L.regions || {})) {
    if (!names.has(name)) continue;
    const w = Math.min(1, r4(r.w)), h = Math.min(1, r4(r.h));
    slots[name] = { segments: [{ region: { x: Math.min(r4(r.x), r4(1 - w)), y: Math.min(r4(r.y), r4(1 - h)), w, h } }] };
  }
  return {
    id: L.id,
    split: lay.split && L.split != null ? r4(L.split) : null,
    slots,
    divider: L.divider?.on && L.divider.width > 0 ? { color: L.divider.color, width: +(+L.divider.width).toFixed(2) } : null,
    background: lay.backgrounds && L.background ? L.background : null,
    pip: lay.pip ? { corner: L.pip.corner, size: r4(L.pip.size), shape: L.pip.shape } : null,
    swap: !!(lay.swap && L.swap),
    blur_overlap: !!(L.blurOverlap && hasCamAndGame(lay)),
    fit_facecam: !!(L.fit && L.regions?.facecam && lay.split && lay.slots.some((s) => s.kind === 'facecam' && s.h === 'S')),
  };
}

/* ---------------- autosave (localStorage, one record per source) ---------------- */
const KEY = (id) => `vc:project:${id}`;
const RECENT = 'vc:recent';

function read(key) {
  try { return JSON.parse(localStorage.getItem(key)); } catch { return null; }
}
function write(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* storage full or blocked: not fatal */ }
}

// id = the server source id. It is kept outside the project (in the session), because
// undo must never bring back an older value of it.
export function saveProject(id, project, extra = {}) {
  if (!id || !project) return;
  write(KEY(id), { project, ...extra, savedAt: Date.now() });
  const recent = (read(RECENT) || []).filter((r) => r.id !== id);
  recent.unshift({ id, filename: project.source.filename, size: project.source.size,
                   lastModified: project.source.lastModified, duration: extra.duration || null, savedAt: Date.now() });
  write(RECENT, recent.slice(0, 8));
}
export const loadProject = (id) => read(KEY(id));
export const recentProjects = () => read(RECENT) || [];
export function forgetProject(id) {
  try { localStorage.removeItem(KEY(id)); } catch { /* ignore */ }
  write(RECENT, recentProjects().filter((r) => r.id !== id));
}
/** A recent project made from this same local file (name + size + date match). */
export function findRecentFor(file) {
  return recentProjects().find((r) => r.filename === file.name && r.size === file.size && r.lastModified === file.lastModified);
}

/* ---------------- RenderSpec for POST /api/render ---------------- */
// W, H = the full-size output, needed to wrap and measure the texts like the preview does
export function buildSpec(p, sourceId, W, H) {
  const layers = p.layers.filter((l) => l.visible).map((l) => {
    const d = { type: l.type, x: r4(l.x), y: r4(l.y), w: Math.max(0.01, r4(l.w)), h: Math.max(0.01, r4(l.h)),
                from: l.from == null ? null : +(+l.from).toFixed(3), to: l.to == null ? null : +(+l.to).toFixed(3) };
    if (d.x + d.w > 1) d.x = r4(1 - d.w);   // rounding must not push the box outside
    if (d.y + d.h > 1) d.y = r4(1 - d.h);
    if (l.type === 'hide') {
      d.effect = l.effect;
      if (l.effect === 'solid') { d.fill = l.fill; d.opacity = r4(l.opacity); }
    } else if (l.type === 'shape') {
      Object.assign(d, { shape: l.shape, fill: l.fill, opacity: r4(l.opacity), radius: r4(l.radius),
                         border: l.borderOn ? l.border : null, border_width: l.borderOn ? Math.round(l.border_width) : 0 });
    } else if (l.type === 'emoji') {
      d.emoji = l.emoji; d.opacity = r4(l.opacity);
    } else if (l.type === 'overlay') {
      d.overlay_id = l.overlay_id; d.opacity = r4(l.opacity);
    } else {
      d.asset_id = l.asset_id; d.opacity = r4(l.opacity);
    }
    return d;
  });
  const texts = (p.texts || []).filter((t) => t.visible).map((t) => textSpec(t, W, H)).filter(Boolean);
  return {
    source_id: sourceId,
    start: +p.start.toFixed(3),
    end: +p.end.toFixed(3),
    output: { ...p.output },
    reframe: { mode: p.reframe.mode, crop_pos: r4(p.reframe.crop_pos) },
    frame: p.frame ? { asset_id: p.frame.asset_id } : null,
    logo: p.logo ? { asset_id: p.logo.asset_id, pos: p.logo.pos, size: r4(p.logo.size), opacity: r4(p.logo.opacity) } : null,
    mute: !!p.mute,
    layers,
    texts,
    layout: p.layout ? layoutSpec(p.layout) : null,
    captions: captionsSpec(p.captions, W),
    // the clip's thumbnail as the first 0.1 s ("cover"), only when switched on (Export step)
    ...(p.coverFrame && p.coverClip ? { cover: { clip_id: p.coverClip } } : {}),
  };
}
