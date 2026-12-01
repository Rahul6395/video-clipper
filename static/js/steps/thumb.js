// The Thumbnail card of the Publish step: pick a frame (the 6 best candidates or the current frame),
// then design the thumbnail and render it on the server (PNG + JPG, 1080×1920 and 1280×720).
//
// The design is kept in the project (p.thumbs[clip id]) -> undo / autosave. The preview canvas draws
// it with the same maths the server uses: the crop (pan / zoom), brightness / contrast / saturation,
// the face zoom box, stickers, the logo and the text (text.js – the same fonts, wrapped and measured
// here, like every text layer).

import { api } from '../api.js';
import { clipIds, clipTitle } from '../clips.js';
import { emojiUrl } from '../emoji.js';
import { CFG } from '../project.js';
import { assetImage } from '../preview.js';
import * as kits from '../publish-kit.js';
import { DEFAULT_FONT, drawTexts, isDevanagari, textBox, textSpec } from '../text.js';
import { $, clamp, fmtTime, toast } from '../ui.js';

const SIZES = { '1080x1920': [1080, 1920], '1280x720': [1280, 720] };
const COLORS = {
  yellow: { label: 'Yellow', color: '#ffd400', outline: '#000000' },
  white: { label: 'White', color: '#ffffff', outline: '#000000' },
  red: { label: 'Red', color: '#ff3b3b', outline: '#ffffff' },
  green: { label: 'Green', color: '#3cff6b', outline: '#000000' },
  cyan: { label: 'Cyan', color: '#22d3ee', outline: '#000000' },
};
const STICKERS = [
  { kind: 'overlay', ref: 'pointers/arrow_right', label: '➡' }, { kind: 'overlay', ref: 'pointers/arrow_left', label: '⬅' },
  { kind: 'overlay', ref: 'pointers/circle', label: '⭕' }, { kind: 'emoji', ref: '1f631', label: '😱' },
  { kind: 'emoji', ref: '1f525', label: '🔥' }, { kind: 'emoji', ref: '1f602', label: '😂' }, { kind: 'emoji', ref: '1f92f', label: '🤯' },
];

let app = null, size = '1080x1920';
const S = {
  cands: new Map(),      // clip id -> [{t, score, url, face_box}]
  busy: new Map(),       // clip id -> 'frames' | 'render'
  files: new Map(),      // clip id -> rendered files [{size, jpg_url, png_url, jpg_bytes…}]
  frames: new Map(),     // frame url -> Image
  overlays: null,        // overlay id -> {file, width, height}
  auto: null,            // {done, total} while "Auto thumbnails for all clips" runs
};
let drag = null, sig = '';

const cid = () => { const p = app.project, id = p?.clips?.active; return id && clipIds(p).includes(id) ? id : null; };
const design = (id = cid()) => app.project.thumbs?.[id];
function setDesign(fn, key) {
  const id = cid();
  app.store.set((p) => { p.thumbs ||= {}; if (p.thumbs[id]) fn(p.thumbs[id], p); }, key ? { key } : undefined);
}

/* ---------------- the design ---------------- */
function textOf(id) {
  const k = kits.K.kits.get(id);
  return (k?.fields.thumbnail_text.value || k?.fields.thumbnail_text.options?.[0] || clipTitle(id) || 'WATCH THIS').slice(0, 40);
}
export function newDesign(id, t, faceBox) {
  return {
    t,
    view: { '1080x1920': { cx: 0.5, cy: 0.5, zoom: 1 }, '1280x720': { cx: 0.5, cy: 0.5, zoom: 1 } },
    text: { value: textOf(id), color: 'yellow', size: 150, y: 0.07 },
    stickers: [],
    logo: false,
    face: { on: false, side: 'right', box: faceBox || null },
    adjust: { brightness: 1.05, contrast: 1.1, saturation: 1.2 },
  };
}

/** The crop (fractions of the source) for a size: the biggest box with its shape, zoomed, around (cx, cy). */
function cropOf(d, sz) {
  const i = app.videoInfo(), [W, H] = SIZES[sz], v = d.view[sz];
  let cw = 1, ch = 1;
  if (i.width / i.height > W / H) cw = (i.height * W / H) / i.width; else ch = (i.width * H / W) / i.height;
  cw /= v.zoom; ch /= v.zoom;
  const x = clamp(v.cx - cw / 2, 0, 1 - cw), y = clamp(v.cy - ch / 2, 0, 1 - ch);
  const r = (n) => Math.round(n * 10000) / 10000;
  return { x: r(x), y: r(y), w: r(Math.min(1, cw)), h: r(Math.min(1, ch)) };
}

function textObj(d, sz) {
  const [W] = SIZES[sz], c = COLORS[d.text.color] || COLORS.yellow;
  const value = d.text.value || '';
  const size = d.text.size * (W / 1080) * (sz === '1280x720' ? 0.62 : 1);   // the landscape one is less tall
  return {
    visible: true, text: value, font: isDevanagari(value) ? 'noto-devanagari-700' : 'montserrat-900', size,
    color: c.color, uppercase: true, outline_color: c.outline, outline_width: Math.round(size * 0.11),
    shadowOn: true, shadow_color: '#000000', shadow_opacity: 0.6, shadow_distance: Math.round(size * 0.06),
    align: 'center', letter_spacing: 0, line_height: 1.0, max_width: 0.94, boxOn: false, box_color: '#000000',
    box_opacity: 0, box_padding: 0, box_radius: 0, ax: 0.5, y: d.text.y, from: null, to: null, anim_in: 'none', anim_out: 'none',
  };
}

/** Where the face zoom box goes (the same maths as face_box_png() on the server). */
function faceRect(d, sz, img) {
  const [W, H] = SIZES[sz], r = d.face.box;
  if (!r || !img) return null;
  const rw = r.w * img.width, rh = r.h * img.height;
  let bw = Math.round(0.45 * W), bh = Math.min(Math.round(bw * rh / rw), Math.round(0.6 * H));
  if (bh === Math.round(0.6 * H)) bw = Math.min(bw, Math.round(bh * rw / rh));
  const m = 0.04;
  return { x: d.face.side === 'left' ? m * W : W - m * W - bw, y: H - m * W - bh, w: bw, h: bh };
}

function stickerRect(s, sz) {
  const [W, H] = SIZES[sz], im = stickerImage(s);
  const ar = im && im.naturalWidth ? im.naturalHeight / im.naturalWidth : 1;
  const w = s.w, h = Math.min(1, w * ar * W / H);
  return { x: clamp(s.x, 0, 1 - w), y: clamp(s.y, 0, 1 - h), w, h };
}

const imgCache = new Map();
function image(url) {
  let im = imgCache.get(url);
  if (!im) { im = new Image(); im.onload = () => draw(); im.src = url; imgCache.set(url, im); }
  return im;
}
function stickerImage(s) {
  if (s.kind === 'emoji') return image(emojiUrl(s.ref));
  const o = S.overlays?.[s.ref];
  return o ? image(`/overlays/${o.file}`) : null;
}
const frameUrl = (t) => api.frameUrl(app.session.sourceId, t, 1920);

/** The ThumbSpec for the server (both sizes). */
function specOf(d) {
  const p = app.project, sizes = {};
  for (const sz of Object.keys(SIZES)) {
    const [W, H] = SIZES[sz];
    const t = textSpec(textObj(d, sz), W, H);
    const layers = d.stickers.map((s) => {
      const r = stickerRect(s, sz);
      const base = { x: r.x, y: r.y, w: r.w, h: r.h, opacity: 1 };
      return s.kind === 'emoji' ? { type: 'emoji', emoji: s.ref, ...base } : { type: 'overlay', overlay_id: s.ref, ...base };
    });
    sizes[sz] = {
      crop: cropOf(d, sz), texts: t ? [t] : [], layers,
      logo: d.logo && p.logo ? { asset_id: p.logo.asset_id, pos: p.logo.pos, size: p.logo.size, opacity: p.logo.opacity } : null,
      face: d.face.on && d.face.box ? { region: d.face.box, side: d.face.side } : null,
    };
  }
  return { t: d.t, adjust: d.adjust, sizes };
}

/* ---------------- server calls ---------------- */
async function waitJob(id) {
  for (;;) {
    const j = await api.job(id);
    if (j.status === 'done') return j.result;
    if (j.status === 'error') throw new Error(j.error);
    await new Promise((r) => setTimeout(r, 500));
  }
}
async function findFrames(id) {
  if (S.busy.get(id)) return null;
  S.busy.set(id, 'frames'); render();
  try {
    const m = app.project.moments.items[id];
    const { id: jid } = await api.thumbCandidates(id, { start: m.start, end: m.end });
    const res = await waitJob(jid);
    S.cands.set(id, res.candidates);
    return res.candidates;
  } catch (e) { toast(`Thumbnail frames: ${e.message}`, 'err', 6000); return null; } finally { S.busy.delete(id); render(); }
}

/** A face box for the face zoom: the facecam region of the layout, the detected facecam, or the frame's face. */
function faceBoxFor(cand) {
  const p = app.project, reg = p.layout?.regions?.facecam || app.session.facecam?.box;
  if (reg) return { x: reg.x, y: reg.y, w: reg.w, h: reg.h };
  const f = cand?.face_box;
  if (!f) return null;
  const cx = f[0] + f[2] / 2, cy = f[1] + f[3] / 2, w = Math.min(1, f[2] * 2.4), h = Math.min(1, f[3] * 2.4);
  return { x: clamp(cx - w / 2, 0, 1 - w), y: clamp(cy - h / 2, 0, 1 - h), w, h };
}

function useFrame(t, cand) {
  const id = cid();
  app.store.set((p) => {
    p.thumbs ||= {};
    if (p.thumbs[id]) { p.thumbs[id].t = t; if (!p.thumbs[id].face.box) p.thumbs[id].face.box = faceBoxFor(cand); }
    else p.thumbs[id] = newDesign(id, t, faceBoxFor(cand));
  });
}

async function renderThumb(id, d) {
  S.busy.set(id, 'render'); render();
  try {
    await document.fonts.ready;
    const { id: jid } = await api.thumbRender(id, specOf(d));
    const res = await waitJob(jid);
    S.files.set(id, res.files);
    return res.files;
  } finally { S.busy.delete(id); render(); }
}

/** "Auto thumbnails for all clips": the best frame + the first thumbnail text + the default design. */
async function autoAll() {
  const ids = clipIds(app.project);
  S.auto = { done: 0, total: ids.length }; render();
  let failed = 0;
  for (const id of ids) {
    try {
      let d = design(id);
      if (!d) {
        const c = S.cands.get(id) || await findFrames(id);
        if (!c?.length) throw new Error('no frames');
        d = newDesign(id, c[0].t, faceBoxFor(c[0]));
        app.store.set((p) => { p.thumbs ||= {}; p.thumbs[id] = d; });
      }
      await loadImage(frameUrl(d.t));
      await renderThumb(id, d);
    } catch (e) { failed++; toast(`${clipTitle(id)}: ${e.message}`, 'err', 5000); }
    S.auto.done++; render();
  }
  S.auto = null; render();
  toast(failed ? `${ids.length - failed} thumbnails made, ${failed} failed` : `${ids.length} thumbnails made`, failed ? 'warn' : 'ok');
}
const loadImage = (url) => new Promise((res) => { const im = image(url); if (im.complete) res(im); else im.addEventListener('load', () => res(im), { once: true }); });

/* ---------------- the preview canvas ---------------- */
function draw() {
  const cv = $('#thCanvas'), d = design();
  if (!cv || !d || cv.offsetParent === null) return;
  const [W, H] = SIZES[size];
  const k = cv.width / W, ctx = cv.getContext('2d');
  ctx.clearRect(0, 0, cv.width, cv.height);
  const im = image(frameUrl(d.t));
  const a = d.adjust, filter = `brightness(${a.brightness}) contrast(${a.contrast}) saturate(${a.saturation})`;
  if (im.complete && im.naturalWidth) {
    const c = cropOf(d, size);
    ctx.filter = filter;
    ctx.drawImage(im, c.x * im.naturalWidth, c.y * im.naturalHeight, c.w * im.naturalWidth, c.h * im.naturalHeight, 0, 0, cv.width, cv.height);
    // face zoom
    const fr = d.face.on && faceRect(d, size, { width: im.naturalWidth, height: im.naturalHeight });
    if (fr) {
      const r = d.face.box, rad = Math.max(4, fr.w / 12) * k;
      ctx.save();
      ctx.beginPath(); ctx.roundRect(fr.x * k, fr.y * k, fr.w * k, fr.h * k, rad); ctx.clip();
      ctx.drawImage(im, r.x * im.naturalWidth, r.y * im.naturalHeight, r.w * im.naturalWidth, r.h * im.naturalHeight,
        fr.x * k, fr.y * k, fr.w * k, fr.h * k);
      ctx.restore();
      ctx.filter = 'none';
      ctx.strokeStyle = '#ffffff'; ctx.lineWidth = Math.max(4, fr.w / 60) * k;
      ctx.beginPath(); ctx.roundRect(fr.x * k, fr.y * k, fr.w * k, fr.h * k, rad); ctx.stroke();
    }
    ctx.filter = 'none';
  }
  for (const s of d.stickers) {
    const si = stickerImage(s), r = stickerRect(s, size);
    if (si?.complete && si.naturalWidth) ctx.drawImage(si, r.x * cv.width, r.y * cv.height, r.w * cv.width, r.h * cv.height);
  }
  const p = app.project, logo = d.logo && p.logo && assetImage(p.logo.asset_id);
  if (logo) {
    const L = p.logo, cw = cv.width, ch = cv.height, lw = cw * Math.max(CFG.maths.logo_size_min, L.size), lh = lw * logo.height / logo.width;
    const mg = cw * CFG.maths.logo_margin;
    const pos = { 'top-left': [mg, mg], 'top-right': [cw - lw - mg, mg], 'bottom-left': [mg, ch - lh - mg],
                  'bottom-right': [cw - lw - mg, ch - lh - mg], center: [(cw - lw) / 2, (ch - lh) / 2] }[L.pos];
    ctx.globalAlpha = L.opacity; ctx.drawImage(logo, pos[0], pos[1], lw, lh); ctx.globalAlpha = 1;
  }
  drawTexts(ctx, [textObj(d, size)], k, W, H, 0, 0, 1, false);
}

function hit(e) {
  const cv = $('#thCanvas'), b = cv.getBoundingClientRect(), d = design();
  const fx = (e.clientX - b.left) / b.width, fy = (e.clientY - b.top) / b.height;
  const [W, H] = SIZES[size];
  for (let i = d.stickers.length - 1; i >= 0; i--) {
    const r = stickerRect(d.stickers[i], size);
    if (fx >= r.x && fx <= r.x + r.w && fy >= r.y && fy <= r.y + r.h) return { kind: 'sticker', i, fx, fy };
  }
  const tb = textBox(textObj(d, size), W, H);
  if (fy >= tb.y && fy <= tb.y + tb.h && fx >= tb.x && fx <= tb.x + tb.w) return { kind: 'text', fx, fy };
  return { kind: 'pan', fx, fy };
}

function bindCanvas() {
  const cv = $('#thCanvas');
  cv.addEventListener('pointerdown', (e) => {
    if (!design()) return;
    drag = hit(e); cv.setPointerCapture(e.pointerId);
    const d = design();
    drag.start = drag.kind === 'sticker' ? { x: d.stickers[drag.i].x, y: d.stickers[drag.i].y }
      : drag.kind === 'text' ? { y: d.text.y } : { ...d.view[size] };
  });
  cv.addEventListener('pointermove', (e) => {
    if (!drag) return;
    const b = cv.getBoundingClientRect(), dx = (e.clientX - b.left) / b.width - drag.fx, dy = (e.clientY - b.top) / b.height - drag.fy;
    const st = drag.start;
    if (drag.kind === 'sticker') setDesign((d) => { d.stickers[drag.i].x = clamp(st.x + dx, 0, 0.95); d.stickers[drag.i].y = clamp(st.y + dy, 0, 0.95); }, 'thDrag');
    else if (drag.kind === 'text') setDesign((d) => { d.text.y = clamp(st.y + dy, 0, 0.9); }, 'thDrag');
    else {
      const c = cropOf(design(), size);
      setDesign((d) => { d.view[size].cx = clamp(st.cx - dx * c.w, 0, 1); d.view[size].cy = clamp(st.cy - dy * c.h, 0, 1); }, 'thDrag');
    }
  });
  const end = () => { drag = null; };
  cv.addEventListener('pointerup', end);
  cv.addEventListener('pointercancel', end);
  cv.addEventListener('wheel', (e) => {
    if (!design()) return;
    e.preventDefault();
    setDesign((d) => { d.view[size].zoom = clamp(d.view[size].zoom * (e.deltaY < 0 ? 1.1 : 1 / 1.1), 1, 4); }, 'thZoom');
  }, { passive: false });
}

/* ---------------- the card ---------------- */
export function init(a) {
  app = a;
  fetch('/overlays/packs.json').then((r) => r.json()).then((d) => {
    S.overlays = Object.fromEntries(d.packs.flatMap((p) => p.items).map((i) => [i.id, i]));
    draw();
  }).catch(() => { S.overlays = {}; });
  bindCanvas();
  $('#thAuto').onclick = autoAll;
  const box = $('#thCard');
  box.addEventListener('click', (e) => {
    const b = e.target.closest('[data-act]'); if (!b) return;
    const act = b.dataset.act, id = cid();
    if (act === 'find') findFrames(id).then((c) => { if (c?.length && !design(id)) useFrame(c[0].t, c[0]); });
    else if (act === 'cand') useFrame(+b.dataset.t, (S.cands.get(id) || []).find((c) => c.t === +b.dataset.t));
    else if (act === 'current') useFrame(Math.round(app.media.time * 10) / 10, null);
    else if (act === 'size') { size = b.dataset.size; sig = ''; render(); }
    else if (act === 'color') setDesign((d) => { d.text.color = b.dataset.color; });
    else if (act === 'sticker') setDesign((d) => { if (d.stickers.length < 8) d.stickers.push({ kind: b.dataset.kind, ref: b.dataset.ref, x: 0.1 + 0.05 * d.stickers.length, y: 0.45, w: b.dataset.kind === 'emoji' ? 0.18 : 0.3 }); });
    else if (act === 'unsticker') setDesign((d) => { d.stickers.splice(+b.dataset.i, 1); });
    else if (act === 'side') setDesign((d) => { d.face.side = b.dataset.side; });
    else if (act === 'render') renderThumb(id, design(id)).then(() => toast('Thumbnail ready (JPG + PNG, both sizes)', 'ok')).catch((err) => toast(`Thumbnail: ${err.message}`, 'err', 7000));
    else if (act === 'auto') autoAll();
    else if (act === 'kittext') setDesign((d) => { d.text.value = textOf(id); });
  });
  box.addEventListener('input', (e) => {
    const el = e.target, k = el.dataset.k; if (!k) return;
    if (k === 'text') setDesign((d) => { d.text.value = el.value; }, 'thText');
    else if (k === 'tsize') setDesign((d) => { d.text.size = +el.value; }, 'thTsize');
    else if (k === 'zoom') setDesign((d) => { d.view[size].zoom = +el.value; }, 'thZoom');
    else if (k === 'face') setDesign((d) => { d.face.on = el.checked; });
    else if (k === 'logo') setDesign((d) => { d.logo = el.checked; });
    else setDesign((d) => { d.adjust[k] = +el.value; }, `th_${k}`);
  });
}

function build(d, id) {
  const opts = (o, v) => Object.entries(o).map(([k, c]) => `<button class="chip${k === v ? ' on' : ''}" data-act="color" data-color="${k}" style="border-color:${c.color}">${c.label}</button>`).join('');
  const p = app.project;
  $('#thSizes').innerHTML = Object.keys(SIZES).map((s) => `<button class="chip${s === size ? ' on' : ''}" data-act="size" data-size="${s}">${s === '1080x1920' ? '9:16 · 1080×1920' : '16:9 · 1280×720'}</button>`).join('');
  $('#thProps').innerHTML = `
        <label class="lbl">Thumbnail text <button class="btn sm" data-act="kittext" title="Use the Publish Kit's thumbnail text">↺ from kit</button></label>
        <input data-k="text" maxlength="40" aria-label="Thumbnail text">
        <div class="chips" style="margin-top:6px">${opts(COLORS, d.text.color)}</div>
        <label class="lbl">Text size</label><input type="range" data-k="tsize" min="80" max="260" step="2" aria-label="Text size">
        <label class="lbl">Zoom (drag the picture to move it)</label><input type="range" data-k="zoom" min="1" max="4" step="0.05" aria-label="Zoom">
        <label class="lbl">Brightness</label><input type="range" data-k="brightness" min="0.5" max="1.5" step="0.02" aria-label="Brightness">
        <label class="lbl">Contrast</label><input type="range" data-k="contrast" min="0.5" max="1.5" step="0.02" aria-label="Contrast">
        <label class="lbl">Saturation</label><input type="range" data-k="saturation" min="0" max="2" step="0.02" aria-label="Saturation">
        <label class="check"><input type="checkbox" data-k="face" ${d.face.box ? '' : 'disabled'}> Face zoom ${d.face.box ? '' : '<span class="muted small">(no face / facecam found)</span>'}</label>
        <div class="chips">${['left', 'right'].map((s) => `<button class="chip${d.face.side === s ? ' on' : ''}" data-act="side" data-side="${s}">${s}</button>`).join('')}</div>
        <label class="check"><input type="checkbox" data-k="logo" ${p.logo ? '' : 'disabled'}> Logo ${p.logo ? '' : '<span class="muted small">(add one in Framing)</span>'}</label>
        <label class="lbl">Stickers (drag them on the picture)</label>
        <div class="chips">${STICKERS.map((s) => `<button class="chip" data-act="sticker" data-kind="${s.kind}" data-ref="${s.ref}" title="Add">${s.label}</button>`).join('')}</div>
        <div class="chips" id="thStickers"></div>`;
  const cv = $('#thCanvas'), [W, H] = SIZES[size];
  cv.width = size === '1080x1920' ? 270 : 480; cv.height = Math.round(cv.width * H / W);
}

function sync(d) {
  const set = (k, v) => { const el = $(`#thProps [data-k=${k}]`); if (!el || document.activeElement === el) return; if (el.type === 'checkbox') el.checked = v; else el.value = v; };
  set('text', d.text.value); set('tsize', d.text.size); set('zoom', d.view[size].zoom);
  set('brightness', d.adjust.brightness); set('contrast', d.adjust.contrast); set('saturation', d.adjust.saturation);
  set('face', d.face.on); set('logo', d.logo);
  for (const c of document.querySelectorAll('#thProps [data-act=color]')) c.classList.toggle('on', c.dataset.color === d.text.color);
  for (const c of document.querySelectorAll('#thProps [data-act=side]')) c.classList.toggle('on', c.dataset.side === d.face.side);
  $('#thStickers').innerHTML = d.stickers.map((s, i) => `<button class="chip on" data-act="unsticker" data-i="${i}" title="Remove">${(STICKERS.find((x) => x.ref === s.ref) || {}).label || '?'} ✕</button>`).join('');
}

export function render() {
  const p = app?.project; if (!p) return;
  const id = cid();
  $('#thCard').classList.toggle('hidden', !id);
  $('#thAuto').disabled = !!S.auto || !clipIds(p).length;
  $('#thAuto').textContent = S.auto ? `Making thumbnails… ${S.auto.done}/${S.auto.total}` : `🖼 Auto thumbnails for all clips (${clipIds(p).length})`;
  if (!id) return;
  if (!S.files.has(id)) { S.files.set(id, []); api.thumbFiles(id).then((r) => { S.files.set(id, r.files); render(); }).catch(() => {}); }
  const d = design(id), busy = S.busy.get(id), cands = S.cands.get(id) || [];
  $('#thFind').disabled = !!busy;
  $('#thFind').textContent = busy === 'frames' ? 'Looking at the clip…' : cands.length ? '↻ Find again' : '🔍 Find the best frames';
  const cs = JSON.stringify([id, cands.map((c) => c.t), d?.t]);
  if (cs !== $('#thCands').dataset.sig) {
    $('#thCands').dataset.sig = cs;
    $('#thCands').innerHTML = cands.map((c) => `<button class="th-cand${d && Math.abs(d.t - c.t) < 0.05 ? ' on' : ''}" data-act="cand" data-t="${c.t}"
        title="${fmtTime(c.t)} · score ${c.score} (sharp ${c.sharp}, bright ${c.bright}, face ${c.face})"><img src="${c.url}" alt="Frame at ${fmtTime(c.t)}"><span>${Math.round(c.score)}</span></button>`).join('')
      + '<button class="th-cand th-now" data-act="current" title="The frame at the player position">Use current frame</button>';
  }
  $('#thEditor').classList.toggle('hidden', !d);
  $('#thRenderRow').classList.toggle('hidden', !d);
  if (!d) { sig = ''; return; }
  const s = `${id}|${size}|${!!d.face.box}|${!!p.logo}`;
  if (s !== sig) { sig = s; build(d, id); }
  sync(d);
  draw();
  $('#thRender').disabled = !!busy;
  $('#thRender').textContent = busy === 'render' ? 'Rendering…' : '🖼 Export thumbnail (JPG + PNG)';
  const files = S.files.get(id) || [];
  $('#thFiles').innerHTML = files.map((f) => `<div class="th-file"><b>${f.width}×${f.height}</b>
      <a class="btn sm" href="${f.jpg_url}" download="thumbnail_${f.size}.jpg">⬇ JPG · ${(f.jpg_bytes / 1024).toFixed(0)} KB</a>
      <a class="btn sm" href="${f.png_url}" download="thumbnail_${f.size}.png">⬇ PNG</a>
      <img src="${f.jpg_url}" alt="Thumbnail ${f.size}" class="th-out"></div>`).join('');
}
