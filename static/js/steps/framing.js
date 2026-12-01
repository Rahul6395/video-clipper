// Framing tab, layout part (Phase 3): layout picker, split / background / bubble / divider options,
// the slot regions on the source player, the divider handle on the preview, and facecam detection.
// Logo, frame and audio stay in adjust.js.
//
// Editing a slot box on the source: drag inside it to move it (once selected), drag any of the 4
// corners to resize it, mouse wheel = bigger / smaller around its centre, and drag on an empty part
// of the picture to draw a new box for the selected slot. The FACECAM box can be any shape; the
// others keep their slot's shape. "Fit band to webcam" sets the split from the FACECAM box's shape.

import { api } from '../api.js';
import { Boxes, resizeBox } from '../boxes.js';
import {
  LAYOUTS, LAYOUT_DATA, dividerYs, fitSplit, fracAspect, freeShape, layoutFromReframe, lockRegion, overlaps, regionOf,
  slotLabel, slotRects, splitOf, zoomOf,
} from '../layouts.js';
import { CFG, hasCamAndGame, newLayout } from '../project.js';
import { outSize } from '../preview.js';
import { $, buildSeg, clamp, setSeg, setVal, toast } from '../ui.js';

let app = null, boxes = null, dragStart = null, optsSig = '', drawing = null;
const L = () => app.project.layout;
const info = () => app.videoInfo();
const outWH = () => { const i = info(); return outSize(app.project.output.format, i.width, i.height); };
const rects = () => { const [W, H] = outWH(); return slotRects(L(), W, H); };

export function selectRegion(name) {
  app.session.selRegion = name;
  if (name !== null) { app.session.selected = null; app.session.selText = null; app.session.tab = 'framing'; }
  app.render();
}

export function init(a) {
  app = a;
  boxes = new Boxes($('#srcOv'), { onSelect: (id) => selectRegion(id.slice(2)), onDrag: drag,
                                   onWheel: (id, steps) => grow(id.slice(2), -steps * 0.06, `rwheel:${id}`),
                                   corners: true });
  $('#srcDraw').addEventListener('pointerdown', drawStart);
  // the divider between bands, dragged on the preview
  const h = document.createElement('div');
  h.className = 'split-handle hidden'; h.title = 'Drag to change the split'; h.id = 'splitHandle';
  $('#pvOv').appendChild(h);
  h.addEventListener('pointerdown', (e) => dragSplit(e, h));
}

/* ---------------- changing the layout (always inside store.set, so it can be undone) ---------------- */

/** Make stored regions fit their slot's (new) shape. Call after the format, split or bubble changes. */
export function relock(p) {
  const i = info(), [W, H] = outSize(p.output.format, i.width, i.height);
  if (!i.width) return;
  // "Fit band to webcam": the split follows the FACECAM box's shape (before the other boxes are locked)
  const lay = LAYOUTS[p.layout.id];
  if (p.layout.fit && p.layout.regions.facecam) {
    const S = fitSplit(lay, p.layout.regions.facecam, i.width, i.height, W, H);
    if (S !== null) p.layout.split = Math.round(S * 10000) / 10000;
  }
  for (const r of slotRects(p.layout, W, H)) {
    const reg = p.layout.regions[r.name];
    if (reg) p.layout.regions[r.name] = lockRegion(reg, r, i.width, i.height);
  }
}

/** The format changed: keep the layout if it exists for that format, else use "full". */
export function onFormatChange(p) {
  if (!p.layout) return;
  if (!LAYOUTS[p.layout.id].formats.includes(p.output.format)) {
    const keep = p.layout;
    p.layout = { ...newLayout('full'), divider: keep.divider, pip: keep.pip };
  }
  relock(p);
}

function setLayout(id) {
  if (L().id === id) return;
  const lay = LAYOUTS[id];
  if (lay.facecam && app.project.noFacecam) return toast('Facecam layouts are off – you said there is no camera.', 'warn');
  app.store.set((p) => {
    const old = p.layout;
    p.layout = { ...newLayout(id), divider: old.divider, pip: old.pip, swap: !!old.swap, blurOverlap: !!old.blurOverlap };
    // keep the facecam / game crops the user already set up
    for (const s of lay.slots) if (old.regions[s.name] && !s.fit) p.layout.regions[s.name] = old.regions[s.name];
    if (hasFacecamSlot(lay) && !p.layout.regions.facecam) smartStart(p);
    relock(p);
  });
  // no detection yet for this video: run it now (its result moves the box if the user hasn't yet)
  if (hasFacecamSlot(lay) && !app.session.facecam) detectFacecam(false);
}

const hasFacecamSlot = (lay) => lay.slots.some((s) => s.kind === 'facecam');

/** A small webcam-shaped (4:3) box on the left middle: 25 % of the source width. */
function smallDefaultBox() {
  const i = info(), w = 0.25, h = Math.min(0.9, w * (i.width / i.height) * 0.75);
  return { x: 0.01, y: (1 - h) / 2, w, h };
}

/**
 * Smart start for the FACECAM box (inside store.set): exactly on the webcam the detector found, else a
 * small box on the left middle with a hint. Never the "as large as possible" crop.
 */
function smartStart(p) {
  const f = app.session.facecam;
  if (f?.state === 'found') {
    p.layout.regions.facecam = { ...f.box };
    app.session.camAuto = false;
    return;
  }
  p.layout.regions.facecam = smallDefaultBox();
  app.session.camAuto = true;              // detection may still move it (until the user edits it)
  if (f && f.state !== 'running') toast('Drag the pink box onto the webcam', 'info', 6000);
}

/** Detection finished: put the box on the webcam (when asked, or when the box is still our default). */
function applyDetected(manual) {
  const f = app.session.facecam, lay = LAYOUTS[L()?.id];
  if (!lay || !hasFacecamSlot(lay)) return;
  if (f.state === 'found' && (manual || app.session.camAuto || !L().regions.facecam)) {
    app.session.camAuto = false;
    app.store.set((p) => { p.layout.regions.facecam = { ...f.box }; relock(p); });
  } else if (f.state !== 'found' && (app.session.camAuto || manual)) {
    toast('Drag the pink box onto the webcam', 'info', 6000);
  }
}

/* ---------------- region boxes on the source ---------------- */
/** The box's shape to keep while resizing (w/h in fractions), or null when it can have any shape. */
const ratioOf = (r) => { const i = info(); return freeShape(r) ? null : fracAspect(r, i.width, i.height); };

/** Store a slot box (inside store.set). The FACECAM box changes the split when "Fit" is on. */
function putRegion(p, name, box) {
  p.layout.regions[name] = box;
  if (name === 'facecam') { app.session.camAuto = false; relock(p); }
}

function drag(id, dx, dy, { corner, gesture, first }) {
  const name = id.slice(2), r = rects().find((x) => x.name === name);
  if (!r) return;
  const i = info();
  if (first) { dragStart = { ...regionOf(L(), r, i.width, i.height) }; return; }
  const s = dragStart;
  app.store.set((p) => {
    const box = corner ? resizeBox(s, corner, dx, dy, ratioOf(r))      // a corner: the opposite one stays put
                       : { ...s, x: clamp(s.x + dx, 0, 1 - s.w), y: clamp(s.y + dy, 0, 1 - s.h) };
    putRegion(p, name, box);
  }, { key: gesture });
}

/** Bigger (amount > 0) or smaller around the box's centre: + / - keys and the mouse wheel. */
function grow(name, amount, key) {
  const r = rects().find((x) => x.name === name); if (!r) return;
  const i = info(), cur = regionOf(L(), r, i.width, i.height);
  const k = 1 + amount, ratio = cur.w / cur.h;
  let w = clamp(cur.w * k, 0.02, 1), h = w / ratio;
  if (h > 1) { h = 1; w = h * ratio; }
  const box = { x: clamp(cur.x + (cur.w - w) / 2, 0, 1 - w), y: clamp(cur.y + (cur.h - h) / 2, 0, 1 - h), w, h };
  app.store.set((p) => putRegion(p, name, box), { key });
}

/* ---- drawing a new box: drag on an empty part of the source while a slot is selected ---- */
function drawStart(e) {
  const name = app.session.selRegion, r = rects().find((x) => x.name === name);
  if (e.button !== 0 || !r) return;
  e.preventDefault();
  const pad = $('#srcDraw'), ov = $('#srcOv').getBoundingClientRect();
  const fx = clamp((e.clientX - ov.left) / ov.width, 0, 1), fy = clamp((e.clientY - ov.top) / ov.height, 0, 1);
  const shape = document.createElement('div'); shape.className = 'draw-rect'; pad.appendChild(shape);
  drawing = { box: null };
  pad.setPointerCapture(e.pointerId);
  const move = (ev) => {
    const dx = (ev.clientX - ov.left) / ov.width - fx, dy = (ev.clientY - ov.top) / ov.height - fy;
    const corner = (dy < 0 ? 'n' : 's') + (dx < 0 ? 'w' : 'e');
    drawing.box = resizeBox({ x: fx, y: fy, w: 0, h: 0 }, corner, dx, dy, ratioOf(r));
    const b = drawing.box;
    Object.assign(shape.style, { left: `${b.x * 100}%`, top: `${b.y * 100}%`, width: `${b.w * 100}%`, height: `${b.h * 100}%` });
  };
  const up = (ev) => {
    pad.removeEventListener('pointermove', move); pad.removeEventListener('pointerup', up); pad.removeEventListener('pointercancel', up);
    shape.remove();
    const b = drawing.box, moved = Math.hypot((ev.clientX - ov.left) / ov.width - fx, (ev.clientY - ov.top) / ov.height - fy);
    drawing = null;
    if (b && moved > 0.01) app.store.set((p) => putRegion(p, name, b));   // a click (no drag) draws nothing
  };
  pad.addEventListener('pointermove', move); pad.addEventListener('pointerup', up); pad.addEventListener('pointercancel', up);
}

export function onKey(e) {
  const name = app.session.selRegion;
  if (name === null) return false;
  if (e.key === 'Escape') { selectRegion(null); return true; }
  const step = e.shiftKey ? 0.02 : 0.005;        // 0.5 % of the video, Shift = 2 %
  const d = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key];
  const sizeKey = { '+': 1, '=': 1, '-': -1, _: -1 }[e.key];       // + / - resize (= and _ : same keys without Shift)
  if (!d && !sizeKey) return false;
  e.preventDefault();
  const r = rects().find((x) => x.name === name); if (!r) return false;
  if (sizeKey) { grow(name, sizeKey * step * 4, `rnudge:${name}`); return true; }   // keeps the box's shape
  const i = info(), cur = regionOf(L(), r, i.width, i.height);
  app.store.set((p) => {
    putRegion(p, name, { ...cur, x: clamp(cur.x + d[0], 0, 1 - cur.w), y: clamp(cur.y + d[1], 0, 1 - cur.h) });
  }, { key: `rnudge:${name}` });
  return true;
}

/* ---------------- the divider between bands (changes the split) ---------------- */
function dragSplit(e, handle) {
  e.preventDefault(); e.stopPropagation();
  const lay = LAYOUTS[L().id], ov = $('#pvOv').getBoundingClientRect();
  // the split is the FACECAM band height: is that band at the top or at the bottom (preset or swap)?
  const cam = rects().find((r) => r.kind === 'facecam');
  const inverted = !!cam && cam.y > 0;
  const gesture = `split:${Date.now()}`;
  handle.setPointerCapture(e.pointerId);
  const move = (ev) => {
    const b = clamp((ev.clientY - ov.top) / ov.height, 0, 1);
    const S = clamp(inverted ? 1 - b : b, lay.split.min, lay.split.max);
    // a split set by hand: "Fit band to webcam" goes off (cover-crop then zooms in further)
    app.store.set((p) => { p.layout.fit = false; p.layout.split = Math.round(S * 1000) / 1000; relock(p); }, { key: gesture });
  };
  const up = () => { handle.removeEventListener('pointermove', move); handle.removeEventListener('pointerup', up); };
  handle.addEventListener('pointermove', move); handle.addEventListener('pointerup', up);
}

/* ---------------- facecam detection ---------------- */
export async function detectFacecam(manual = false) {
  const s = app.session, p = app.project;
  if (!s.sourceId || s.upload.state !== 'done' || s.facecam?.state === 'running') return;
  s.facecam = { state: 'running' };
  app.render();
  try {
    const { id } = await fetch(`/api/sources/${s.sourceId}/detect-facecam`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ start: p.start, end: p.end }),
    }).then(async (r) => { if (!r.ok) throw new Error((await r.json()).detail); return r.json(); });
    let j;
    for (;;) {
      j = await api.job(id);
      if (j.status === 'done' || j.status === 'error') break;
      await new Promise((r) => setTimeout(r, 500));
    }
    if (j.status === 'error') throw new Error(j.error);
    s.facecam = j.result.found ? { state: 'found', box: j.result.box, confidence: j.result.confidence, answered: false }
                               : { state: 'none' };
    if (j.result.found && s.tab !== 'framing') toast('A camera was found – see the Framing tab.', 'info');
    if (!j.result.found && manual) toast('No camera found. Drag the pink box onto the webcam.', 'warn', 5000);
  } catch (e) {
    s.facecam = { state: 'error', error: e.message };
    if (manual) toast(`Facecam detection failed: ${e.message}`, 'err');
  }
  applyDetected(manual);
  app.render();
}

function answer(kind) {
  const s = app.session, box = s.facecam.box;
  s.facecam.answered = true;
  if (kind === 'none') {
    app.store.set((p) => {
      p.noFacecam = true;
      if (LAYOUTS[p.layout.id].facecam) p.layout = { ...newLayout('full'), divider: p.layout.divider };
    });
    return;
  }
  app.store.set((p) => {
    p.noFacecam = false;
    const lay = LAYOUTS[p.layout.id];
    if (!lay.facecam) {
      const id = LAYOUTS.facecam_game.formats.includes(p.output.format) ? 'facecam_game' : 'facecam_pip';
      p.layout = { ...newLayout(id), divider: p.layout.divider, pip: p.layout.pip };
    }
    p.layout.regions.facecam = { ...box };     // exactly the webcam (any shape)
    relock(p);
  });
  s.camAuto = false;
  if (kind === 'adjust') {
    selectRegion('facecam');
    toast('Drag the FACECAM box on the source (corner = size). Arrow keys move it.', 'info', 6000);
  }
}

/* ---------------- render ---------------- */
function layoutIcon(lay, fmt) {
  const [W, H] = CFG.formats[fmt].size || [1920, 1080];
  const Lt = { id: lay.id, split: null, regions: {}, pip: { corner: lay.pip?.corner, size: lay.pip?.size, shape: lay.pip?.shape } };
  const rs = slotRects(Lt, W, H);
  const icoW = Math.round(54 * W / H);
  let inner = '';
  for (const r of rs) {
    let { x, y, w, h } = r;
    if (r.fit) { h = Math.round(W * 9 / 16); y = Math.round((H - h) / 2); if (h > H) { h = H; y = 0; } }   // a 16:9 game, fitted
    const radius = r.pip === 'circle' ? '50%' : r.pip === 'rounded' ? '25%' : '2px';
    inner += `<i style="left:${x / W * 100}%;top:${y / H * 100}%;width:${w / W * 100}%;height:${h / H * 100}%;` +
             `background:${LAYOUT_DATA.kinds[r.kind].color};border-radius:${radius};opacity:.9"></i>`;
  }
  return `<div class="lay-ico${lay.background === 'blur' ? ' blur' : ''}" style="width:${icoW}px">${inner}</div>`;
}

function renderPicker() {
  const p = app.project, grid = $('#layGrid');
  const sig = `${p.output.format}|${p.layout.id}|${p.noFacecam}`;
  if (grid.dataset.sig === sig) return;
  grid.dataset.sig = sig;
  grid.innerHTML = '';
  for (const lay of LAYOUT_DATA.layouts.filter((l) => l.formats.includes(p.output.format))) {
    const b = document.createElement('button');
    b.className = 'lay-card' + (lay.id === p.layout.id ? ' on' : '');
    b.disabled = !!(lay.facecam && p.noFacecam);
    b.title = b.disabled ? 'Off: you said there is no camera' : lay.name;
    b.innerHTML = layoutIcon(lay, p.output.format) + `<span></span>`;
    b.querySelector('span').textContent = lay.name;
    b.onclick = () => setLayout(lay.id);
    grid.appendChild(b);
  }
  $('#layHint').innerHTML = p.noFacecam
    ? 'Facecam layouts are off (no camera). <button class="btn sm" id="camAgain">🔍 Detect again</button>' : '';
  $('#camAgain')?.addEventListener('click', () => { app.store.set((x) => { x.noFacecam = false; }); detectFacecam(true); });
}

function renderBanner() {
  const s = app.session, el = $('#camBanner'), f = s.facecam;
  const show = f && ((f.state === 'found' && !f.answered) || f.state === 'running');
  el.classList.toggle('hidden', !show);
  if (!show) { el.dataset.sig = ''; return; }
  const sig = f.state;
  if (el.dataset.sig === sig) return;
  el.dataset.sig = sig;
  el.className = 'notice info';
  if (f.state === 'running') { el.textContent = '🔍 Looking for a facecam…'; return; }
  el.innerHTML = `<b>A camera was found</b> (Facecam frame on the source). Is it your facecam?
    <div class="row" style="margin-top:8px"><button class="btn sm primary" data-a="confirm">✓ Confirm</button>
    <button class="btn sm" data-a="adjust">✎ Adjust</button><button class="btn sm" data-a="none">No camera</button></div>`;
  el.querySelectorAll('[data-a]').forEach((b) => { b.onclick = () => answer(b.dataset.a); });
}

function renderOptions() {
  const p = app.project, lay = LAYOUTS[p.layout.id], box = $('#layOpts'), Lx = p.layout;
  const rs = rects(), bands = dividerYs(rs, outWH()[1]).length > 0;
  const canFit = lay.split && lay.slots.some((s) => s.kind === 'facecam' && s.h === 'S');
  const sig = [lay.id, !!lay.split, !!lay.backgrounds, !!lay.pip, bands, Lx.divider.on, rs.map((r) => r.name).join(',')].join('|');
  if (sig !== optsSig) {
    optsSig = sig;
    let h = '';
    if (lay.split) h += `<div class="field"><label class="lbl">Facecam band <span class="val" id="loSplitV"></span></label>
      <div class="row"><input id="loSplit" type="range" min="${lay.split.min * 100}" max="${lay.split.max * 100}" step="1" style="flex:1">
      ${lay.swap ? '<button class="btn sm" id="loSwap" title="Facecam band and game band change places">⇅ Swap</button>' : ''}</div>
      <div class="hint">Or drag the line on the preview.</div>
      ${canFit ? `<label class="check" style="margin-top:6px"><input id="loFit" type="checkbox"> Fit band to webcam</label>
      <div class="hint">The band takes the FACECAM box's shape, so none of the webcam is cut. Moving the split by hand turns it off.</div>` : ''}</div>`;
    if (hasCamAndGame(lay)) h += `<div class="field"><div class="notice warn hidden" id="loOverlap">
      The GAME box also shows the small webcam, so it will be in the video twice.</div>
      <label class="check"><input id="loBlurOv" type="checkbox"> Blur the small webcam inside the game band</label></div>`;
    if (lay.backgrounds) h += `<div class="field"><span class="lbl">Background</span><div class="seg" id="loBg"></div></div>`;
    if (lay.pip) h += `<div class="field"><span class="lbl">Bubble corner</span><div class="seg" id="loCorner"></div></div>
      <div class="field grid2"><div><span class="lbl">Shape</span><select id="loShape">
        <option value="circle">Circle</option><option value="rounded">Rounded</option><option value="rect">Rectangle</option></select></div>
      <div><label class="lbl">Size <span class="val" id="loSizeV"></span></label>
        <input id="loSize" type="range" min="${lay.pip.size_min * 100}" max="${lay.pip.size_max * 100}" step="1"></div></div>`;
    if (bands) h += `<div class="field"><label class="check"><input id="loDiv" type="checkbox"> Line between the bands</label>
      ${Lx.divider.on ? `<div class="grid2" style="margin-top:8px"><div><label class="lbl">Colour</label><input id="loDivC" type="color"></div>
      <div><label class="lbl">Width (px)</label><input id="loDivW" type="number" min="0" max="${LAYOUT_DATA.divider.width_max}" step="1"></div></div>` : ''}</div>`;
    h += `<span class="lbl">What fills each slot – drag the boxes on the source</span><div id="loSlots"></div>
      <div class="hint">Smaller box = bigger in the video. Select a slot, then drag on the source to draw its box.
      Corners resize, the mouse wheel zooms.</div>`;
    box.innerHTML = h;

    const set = (fn, key) => app.store.set((x) => { fn(x); relock(x); }, { key });
    // a split set by hand turns "Fit band to webcam" off
    $('#loSplit')?.addEventListener('input', (e) => set((x) => { x.layout.fit = false; x.layout.split = e.target.value / 100; }, 'losplit'));
    $('#loFit')?.addEventListener('change', (e) => set((x) => { x.layout.fit = e.target.checked; }));
    // swap: only the band order changes; the split (facecam band height) and both crops stay
    $('#loSwap')?.addEventListener('click', () => set((x) => { x.layout.swap = !x.layout.swap; }));
    $('#loBlurOv')?.addEventListener('change', (e) => set((x) => { x.layout.blurOverlap = e.target.checked; }));
    if (lay.backgrounds) buildSeg($('#loBg'), 'lobg', { blur: 'Blurred', black: 'Black' }, (v) => set((x) => { x.layout.background = v; }));
    if (lay.pip) {
      buildSeg($('#loCorner'), 'locorner', { 'top-left': '↖', 'top-right': '↗', 'bottom-left': '↙', 'bottom-right': '↘' },
        (v) => set((x) => { x.layout.pip.corner = v; }));
      $('#loShape').addEventListener('change', (e) => set((x) => { x.layout.pip.shape = e.target.value; }));
      $('#loSize').addEventListener('input', (e) => set((x) => { x.layout.pip.size = e.target.value / 100; }, 'losize'));
    }
    $('#loDiv')?.addEventListener('change', (e) => set((x) => { x.layout.divider.on = e.target.checked; }));
    $('#loDivC')?.addEventListener('input', (e) => set((x) => { x.layout.divider.color = e.target.value; }, 'lodivc'));
    $('#loDivW')?.addEventListener('change', (e) => set((x) => {
      x.layout.divider.width = clamp(Math.round(+e.target.value || 0), 0, LAYOUT_DATA.divider.width_max);
    }));
  }
  // values
  if (lay.split) { const S = splitOf(lay, Lx.split); setVal($('#loSplit'), Math.round(S * 100)); $('#loSplitV').textContent = `${Math.round(S * 100)}%`; }
  if (lay.backgrounds) setSeg($('#loBg'), Lx.background || lay.background);
  if (lay.pip) {
    setSeg($('#loCorner'), Lx.pip.corner); setVal($('#loShape'), Lx.pip.shape);
    setVal($('#loSize'), Math.round(Lx.pip.size * 100)); $('#loSizeV').textContent = `${Math.round(Lx.pip.size * 100)}%`;
  }
  const dv = $('#loDiv'); if (dv) dv.checked = Lx.divider.on;
  const fit = $('#loFit'); if (fit) fit.checked = !!Lx.fit;
  $('#loSwap')?.classList.toggle('on', !!Lx.swap);
  if (hasCamAndGame(lay)) {
    const i = info(), hit = i.width ? Object.keys(overlaps(Lx, rs, i.width, i.height)).length > 0 : false;
    $('#loOverlap').classList.toggle('hidden', !hit || !!Lx.blurOverlap);
    $('#loBlurOv').checked = !!Lx.blurOverlap;
  }
  setVal($('#loDivC'), Lx.divider.color); setVal($('#loDivW'), Lx.divider.width);

  // one row per slot
  const slots = $('#loSlots'), f = app.session.facecam;
  slots.innerHTML = '';
  for (const r of rs) {
    const row = document.createElement('div');
    row.className = 'slot-row' + (app.session.selRegion === r.name ? ' sel' : '');
    row.innerHTML = `<span class="dot" style="background:${LAYOUT_DATA.kinds[r.kind].color}"></span><span class="nm"></span>`;
    const iv = info();
    const z = iv.width ? zoomOf(r, regionOf(Lx, r, iv.width, iv.height), iv.width, iv.height) : 0;
    row.querySelector('.nm').textContent = slotLabel(r) + (z ? ` ${z.toFixed(1)}× ${z >= 1 ? 'bigger' : 'smaller'}` : '');
    if (r.kind === 'facecam') {
      const d = document.createElement('button');
      d.className = 'btn sm'; d.textContent = f?.state === 'running' ? '🔍 …' : '🔍 Detect facecam';
      d.disabled = f?.state === 'running' || app.session.upload.state !== 'done';
      d.title = app.session.upload.state !== 'done' ? 'Available when the upload is finished' : 'Find the webcam automatically';
      d.onclick = (e) => { e.stopPropagation(); detectFacecam(true); };
      row.appendChild(d);
    }
    if (Lx.regions[r.name]) {
      const reset = document.createElement('button');
      reset.className = 'btn sm'; reset.textContent = 'Reset crop';
      reset.onclick = (e) => { e.stopPropagation(); app.store.set((x) => { delete x.layout.regions[r.name]; }); };
      row.appendChild(reset);
    }
    row.onclick = () => selectRegion(r.name);
    slots.appendChild(row);
  }
}

export function render() {
  const p = app.project;
  if (!p) return;
  // projects from before layouts: turn mode + crop position into a layout (no undo step)
  if (!p.layout && info().width) {
    const i = info(), [W, H] = outWH();
    app.store.set((x) => { x.layout = { ...newLayout(), ...layoutFromReframe(x.reframe, i.width, i.height, W, H) }; },
                  { history: false });
    return;
  }
  if (!p.layout) return;
  if (app.session.selRegion !== null && !rects().some((r) => r.name === app.session.selRegion)) app.session.selRegion = null;
  // look for a facecam once, as soon as the video is on the server
  if (!app.session.facecam && app.session.upload.state === 'done' && app.session.sourceId) detectFacecam(false);
  renderBanner();
  renderPicker();
  renderOptions();
}

/** Every frame: region boxes on the source, the detected-camera outline, the divider handle on the preview. */
export function frame(srcRect, pvRect) {
  const p = app.project;
  if (!p?.layout) return;
  const i = info(), rs = rects();
  boxes.place(srcRect);
  // drawing a new box is possible while a slot is selected in this tab
  $('#srcDraw').classList.toggle('on', !!srcRect && app.session.tab === 'framing' && app.session.selRegion !== null);
  boxes.sync(srcRect && i.width ? rs.map((r) => {
    const reg = regionOf(p.layout, r, i.width, i.height);
    return { id: `r:${r.name}`, name: slotLabel(r), ...reg, color: LAYOUT_DATA.kinds[r.kind].color };
  }) : [], app.session.selRegion !== null ? `r:${app.session.selRegion}` : null);

  // the camera the detector found, while the user hasn't answered yet
  let g = $('#camGuess');
  const f = app.session.facecam, showGuess = srcRect && f?.state === 'found' && !f.answered;
  if (showGuess && !g) {
    g = document.createElement('div'); g.id = 'camGuess'; g.className = 'cam-guess';
    g.innerHTML = '<span>Facecam?</span>'; $('#srcOv').appendChild(g);
  }
  if (g) {
    g.classList.toggle('hidden', !showGuess);
    if (showGuess) Object.assign(g.style, { left: `${f.box.x * 100}%`, top: `${f.box.y * 100}%`, width: `${f.box.w * 100}%`, height: `${f.box.h * 100}%` });
  }

  // divider handle
  const lay = LAYOUTS[p.layout.id], h = $('#splitHandle');
  const ys = lay.split ? dividerYs(rs, outWH()[1]) : [];
  h.classList.toggle('hidden', !ys.length || !pvRect);
  if (ys.length && pvRect) h.style.top = `${ys[0] / outWH()[1] * 100}%`;
}
