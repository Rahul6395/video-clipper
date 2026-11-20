// Layers tab: hide areas (on the source), shapes and images (on the output).
// Every change goes through app.store.set(), so it can be undone and is autosaved.
//
// A layer: {id, type, name, visible, x, y, w, h, from, to, ...type options}
//   hide : effect, fill, opacity            shape: shape, fill, opacity, radius, borderOn, border, border_width
//   image: asset_id, aspect, opacity        emoji: emoji (id from emoji.json), aspect = 1, opacity
//   overlay: overlay_id (from overlays/packs.json), aspect, stretch (border frames fill the canvas), opacity
// x, y, w, h are fractions 0-1 (hide = of the source, shape/image = of the output canvas).

import { api } from '../api.js';
import { Boxes } from '../boxes.js';
import { openEmojiPicker } from '../emoji.js';
import { CFG } from '../project.js';
import { activeAt, outSize, primeAsset } from '../preview.js';
import { $, clamp, setVal, toast } from '../ui.js';

const ICONS = { hide: '▨', shape: '◆', image: '🖼', emoji: '😀', overlay: '✦' };
// resize keeps the picture's shape (border frames are meant to stretch over the whole canvas)
const keepsShape = (l) => l.type === 'image' || l.type === 'emoji' || (l.type === 'overlay' && !l.stretch);
const EFFECT_HINTS = {
  blur: 'Strong blur over the area.',
  pixelate: 'Big square blocks. Hides faces and text (a flat colour stays that colour).',
  solid: 'Covers the area with a colour.',
  remove: 'Fills the area from the pixels around it. Best for small, fixed watermarks. (The preview shows a blur instead.)',
};

let app = null;
let srcBoxes = null, pvBoxes = null;
let dragStart = null;
let propsSig = '';

const layers = () => app.project?.layers || [];
const byId = (id) => layers().find((l) => l.id === id);
const sel = () => byId(app.session.selected);
const outWH = () => { const i = app.videoInfo(); return outSize(app.project.output.format, i.width, i.height); };

export function select(id) {
  app.session.selected = id;
  if (id !== null) { app.session.selText = null; app.session.selRegion = null; app.session.tab = 'layers'; }   // clicking a box opens its properties
  propsSig = '';
  app.render();
}

export function init(a) {
  app = a;
  srcBoxes = new Boxes($('#srcOv'), { onSelect: select, onDrag: drag });
  pvBoxes = new Boxes($('#pvOv'), { onSelect: select, onDrag: drag });

  $('#addHide').onclick = () => addLayer({ type: 'hide', name: `Hide area ${count('hide') + 1}`, effect: 'blur',
    x: 0.65, y: 0.05, w: 0.3, h: 0.25, fill: '#000000', opacity: 1 });
  $('#addShape').onclick = () => addLayer({ type: 'shape', name: `Shape ${count('shape') + 1}`, shape: 'rounded',
    x: 0.05, y: 0.78, w: 0.9, h: 0.14, fill: '#000000', opacity: 0.6, radius: 0.3,
    borderOn: false, border: '#ffffff', border_width: 4 });
  $('#addImage').addEventListener('change', async (e) => {
    const f = e.target.files[0]; e.target.value = '';
    if (!f) return;
    if (f.size > CFG.limits.max_image_mb * 1024 * 1024) return toast(`Image is larger than ${CFG.limits.max_image_mb} MB`, 'err');
    try {
      toast(`Uploading ${f.name}…`, 'info', 1500);
      const a = await api.uploadAsset(f);               // uploaded once, then used by id
      const img = new Image(); img.src = URL.createObjectURL(f); primeAsset(a.asset_id, img);
      const l = { type: 'image', name: f.name, asset_id: a.asset_id, aspect: a.width / a.height,
                  x: 0, y: 0, w: 0.3, h: 0.1, opacity: 1 };
      fitImage(l, 0.3);
      l.x = (1 - l.w) / 2; l.y = (1 - l.h) / 2;
      addLayer(l);
    } catch (err) { toast(err.message, 'err', 6000); }
  });
  $('#addEmojiL').onclick = (e) => openEmojiPicker(e.currentTarget, (em) => addEmoji(em));
  $('#resetLayers').onclick = () => {
    if (!layers().length) return;
    app.store.set((p) => { p.layers = []; });
    app.session.selected = null;
    toast('All layers removed. Press Ctrl+Z to undo.', 'info');
  };
}

const count = (type) => layers().filter((l) => l.type === type).length;

/** Add an overlay from the library at its default place and size (frames fill the whole canvas). */
export function addOverlay(item) {
  const l = { type: 'overlay', name: item.name, overlay_id: item.id, file: item.file, thumb: item.thumb,
              aspect: item.width / item.height, stretch: !!item.stretch, animated: !!item.animated,
              opacity: 1, x: 0, y: 0, w: 1, h: 1 };
  if (!l.stretch) {
    fitImage(l, item.w);
    l.x = clamp(item.x, 0, 1 - l.w); l.y = clamp(item.y, 0, 1 - l.h);
  }
  addLayer(l);
}

/** Add an emoji sticker (square). near = a text box {x, y, w, h}: put the emoji just right of it. */
export function addEmoji(em, near = null) {
  const l = { type: 'emoji', name: em.name, emoji: em.id, aspect: 1, opacity: 1, x: 0, y: 0, w: 0.16, h: 0.1 };
  fitImage(l, 0.16);
  if (near) { l.x = clamp(near.x + near.w + 0.01, 0, 1 - l.w); l.y = clamp(near.y + near.h / 2 - l.h / 2, 0, 1 - l.h); }
  else { l.x = (1 - l.w) / 2; l.y = (1 - l.h) / 2; }
  addLayer(l);
}

function addLayer(l) {
  if (layers().length >= CFG.layers.max_layers) return toast(`Max ${CFG.layers.max_layers} layers`, 'warn');
  let id;
  app.store.set((p) => {
    id = p.nextLayerId++;
    p.layers.push({ ...l, id, visible: true, from: null, to: null });   // new layers go on top
  });
  select(id);
}
function update(id, fn, key) {
  app.store.set((p) => { const l = p.layers.find((x) => x.id === id); if (l) fn(l, p); }, { key });
}
function removeLayer(id) {
  app.store.set((p) => { p.layers = p.layers.filter((x) => x.id !== id); });
  if (app.session.selected === id) app.session.selected = null;
}
function moveLayer(id, dir) {   // +1 = up (towards the top)
  app.store.set((p) => {
    const i = p.layers.findIndex((l) => l.id === id), j = i + dir;
    if (i >= 0 && j >= 0 && j < p.layers.length) [p.layers[i], p.layers[j]] = [p.layers[j], p.layers[i]];
  });
}

/** Set an image layer's width and work out the height that keeps the picture's shape on the output. */
function fitImage(l, w, [W, H] = outWH()) {
  l.w = w; l.h = w * W / (H * l.aspect);
  if (l.y + l.h > 1) { l.h = Math.max(0.01, 1 - l.y); l.w = l.h * H * l.aspect / W; }
  if (l.x + l.w > 1) { l.w = Math.max(0.01, 1 - l.x); l.h = l.w * W / (H * l.aspect); }
  l.w = Math.max(0.01, l.w); l.h = Math.max(0.01, l.h);
}
/** When the output size changes (9:16 <-> 1:1 <-> 16:9), images keep their shape. Call inside store.set. */
export function refitImages(p, W, H) {
  for (const l of p.layers) if (keepsShape(l)) fitImage(l, l.w, [W, H]);
}
function keepInside(l) {
  l.w = clamp(l.w, 0.01, 1); l.h = clamp(l.h, 0.01, 1);
  l.x = clamp(l.x, 0, 1 - l.w); l.y = clamp(l.y, 0, 1 - l.h);
}

/* ---- dragging a box (move or resize) ---- */
function drag(id, dx, dy, { resize, shift, gesture, first }) {
  const cur = byId(id); if (!cur) return;
  if (first) { dragStart = { x: cur.x, y: cur.y, w: cur.w, h: cur.h }; return; }
  const s = dragStart;
  update(id, (l) => {
    if (!resize) { l.x = clamp(s.x + dx, 0, 1 - l.w); l.y = clamp(s.y + dy, 0, 1 - l.h); }
    else if (keepsShape(l) && !shift) { l.x = s.x; l.y = s.y; fitImage(l, clamp(s.w + dx, 0.01, 1 - s.x)); }
    else { l.w = clamp(s.w + dx, 0.01, 1 - l.x); l.h = clamp(s.h + dy, 0.01, 1 - l.y); }
  }, gesture);   // the whole drag = one undo step
}

/* ---- keyboard: Delete / arrows / Esc ---- */
export function onKey(e) {
  const l = sel();
  if (e.key === 'Escape' && app.session.selected !== null) { select(null); return true; }
  if (!l) return false;
  if (e.key === 'Delete') { e.preventDefault(); removeLayer(l.id); return true; }
  const step = e.shiftKey ? 0.05 : 0.01;
  const d = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key];
  if (!d) return false;
  e.preventDefault();   // don't scroll the page / seek the video
  update(l.id, (x) => { x.x = clamp(x.x + d[0], 0, 1 - x.w); x.y = clamp(x.y + d[1], 0, 1 - x.h); }, `nudge:${l.id}`);
  return true;
}

/* ---- list ---- */
function renderList() {
  const list = $('#layerList'), all = layers(), n = all.length;
  list.innerHTML = '';
  if (!n) list.innerHTML = '<div class="empty">No layers yet. Hide a watermark or facecam, add a caption bar or a sticker.</div>';
  [...all].reverse().forEach((l, k) => {
    const row = document.createElement('div');
    row.className = 'lrow' + (l.id === app.session.selected ? ' sel' : '');
    const icon = l.type === 'emoji' ? `<img src="/emoji/thumbs/${l.emoji}.png" alt="">`
      : l.type === 'overlay' ? `<img src="/overlays/${l.thumb}" alt="">` : ICONS[l.type];
    row.innerHTML = `<span class="ic">${icon}</span><span class="nm"></span><span class="tm"></span>
      <button class="btn eye${l.visible ? '' : ' off'}" title="${l.visible ? 'Hide' : 'Show'} (hidden layers are not exported)" aria-label="Show or hide">👁</button>
      <button class="btn" title="Move up" aria-label="Move up" ${k === 0 ? 'disabled' : ''}>↑</button>
      <button class="btn" title="Move down" aria-label="Move down" ${k === n - 1 ? 'disabled' : ''}>↓</button>
      <button class="btn" title="Remove (Del)" aria-label="Remove">✕</button>`;
    row.querySelector('.nm').textContent = l.name;   // textContent: file names are not HTML
    if (l.from != null) row.querySelector('.tm').textContent = '⏱';
    const [eye, up, down, del] = row.querySelectorAll('button');
    row.onclick = () => select(l.id);
    eye.onclick = (e) => { e.stopPropagation(); update(l.id, (x) => { x.visible = !x.visible; }); };
    up.onclick = (e) => { e.stopPropagation(); moveLayer(l.id, +1); };
    down.onclick = (e) => { e.stopPropagation(); moveLayer(l.id, -1); };
    del.onclick = (e) => { e.stopPropagation(); removeLayer(l.id); };
    list.appendChild(row);
  });
  $('#layerCount').textContent = n ? `${n}` : '';
  const full = n >= CFG.layers.max_layers;
  $('#addHide').disabled = $('#addShape').disabled = $('#addImage').disabled = full;
  $('#addImageBtn').classList.toggle('disabled', full);
}

/* ---- properties of the selected layer ---- */
function buildProps(l) {
  const box = $('#layerProps');
  const opts = (o, v) => Object.entries(o).map(([k, t]) => `<option value="${k}"${k === v ? ' selected' : ''}>${t}</option>`).join('');
  const slider = (k, label) => `<label class="lbl">${label} <span class="val" data-v="${k}"></span></label>
    <input data-k="${k}" type="range" min="0" max="100">`;
  let h = `<div class="field"><label class="lbl">Name</label><input data-k="name" type="text" maxlength="40"></div>`;
  if (l.type === 'hide') {
    h += `<div class="field"><label class="lbl">Effect</label><select data-k="effect">${opts(CFG.layers.hide_effects, l.effect)}</select>
      <div class="hint">${EFFECT_HINTS[l.effect]}</div></div>`;
    if (l.effect === 'solid') h += `<div class="field grid2"><div><label class="lbl">Colour</label><input data-k="fill" type="color"></div><div>${slider('opacity', 'Opacity')}</div></div>`;
  } else if (l.type === 'shape') {
    h += `<div class="field"><label class="lbl">Shape</label><select data-k="shape">${opts(CFG.layers.shapes, l.shape)}</select></div>
      <div class="field grid2"><div><label class="lbl">Fill colour</label><input data-k="fill" type="color"></div><div>${slider('opacity', 'Fill opacity')}</div></div>`;
    if (l.shape === 'rounded') h += `<div class="field">${slider('radius', 'Corner radius')}</div>`;
    h += `<div class="field"><label class="check"><input data-k="borderOn" type="checkbox"> Border</label>`;
    if (l.borderOn) h += `<div class="grid2" style="margin-top:8px"><div><label class="lbl">Colour</label><input data-k="border" type="color"></div>
      <div><label class="lbl">Width (px at export size)</label><input data-k="border_width" type="number" min="0" max="${CFG.layers.max_border_px}" step="1"></div></div>`;
    h += `</div>`;
  } else {
    h += `<div class="field">${slider('opacity', 'Opacity')}</div>`;
  }
  h += `<div class="field"><label class="lbl">Position &amp; size (% of the ${l.type === 'hide' ? 'source video' : 'output'})</label>
    <div class="grid4">${['x', 'y', 'w', 'h'].map((k) => `<div><label class="lbl">${k.toUpperCase()}</label>
      <input data-pos="${k}" type="number" step="0.5" min="0" max="100"></div>`).join('')}</div></div>`;
  const ranged = l.from != null;
  h += `<div class="field"><span class="lbl">Show</span>
    <div class="seg"><label><input type="radio" name="lt" value="all"${ranged ? '' : ' checked'}>Whole clip</label>
    <label><input type="radio" name="lt" value="range"${ranged ? ' checked' : ''}>From – To</label></div>`;
  if (ranged) h += `<div class="grid2" style="margin-top:8px">
      <div><label class="lbl">From (sec)</label><input data-t="from" type="number" min="0" step="0.1">
        <button class="btn sm block" data-set="from" style="margin-top:4px">Set from here</button></div>
      <div><label class="lbl">To (sec)</label><input data-t="to" type="number" min="0" step="0.1">
        <button class="btn sm block" data-set="to" style="margin-top:4px">Set to here</button></div>
    </div><div class="hint">Seconds of the original video (the playhead of the source player).</div>`;
  h += `</div>`;
  box.innerHTML = h;

  // every input writes straight into the layer (sliders = one undo step per drag)
  box.querySelectorAll('[data-k]').forEach((el) => {
    const k = el.dataset.k;
    const live = el.type === 'range' || el.type === 'color' || el.type === 'text';
    el.addEventListener(live ? 'input' : 'change', () => {
      const v = el.type === 'checkbox' ? el.checked : el.type === 'range' ? el.value / 100
        : el.type === 'number' ? clamp(Math.round(+el.value || 0), 0, CFG.layers.max_border_px) : el.value;
      update(l.id, (x) => { x[k] = v; }, `prop:${l.id}:${k}`);
    });
  });
  box.querySelectorAll('[data-pos]').forEach((el) => el.addEventListener('change', () => {
    const k = el.dataset.pos, v = clamp((+el.value || 0) / 100, k === 'w' || k === 'h' ? 0.01 : 0, 1);
    update(l.id, (x) => {
      if (keepsShape(x) && k === 'w') fitImage(x, Math.min(v, 1 - x.x));
      else if (keepsShape(x) && k === 'h') { const [W, H] = outWH(); fitImage(x, Math.min(1 - x.x, v * H * x.aspect / W)); }
      else x[k] = v;
      keepInside(x);
    });
  }));
  box.querySelectorAll('input[name=lt]').forEach((el) => el.addEventListener('change', () => {
    const p = app.project;
    update(l.id, (x) => {
      if (el.value === 'all') { x.from = x.to = null; } else { x.from = +p.start.toFixed(2); x.to = +p.end.toFixed(2); }
    });
  }));
  box.querySelectorAll('[data-t]').forEach((el) => el.addEventListener('change', () => setTime(l.id, el.dataset.t, +el.value)));
  box.querySelectorAll('[data-set]').forEach((el) => el.addEventListener('click', () => setTime(l.id, el.dataset.set, app.media.time)));
}
/** Set "from" or "to" and keep from < to. */
function setTime(id, which, v) {
  const max = app.videoInfo().duration || 1e6;
  v = clamp(+v || 0, 0, max);
  update(id, (l) => {
    if (which === 'from') { l.from = v; if (l.to <= v) l.to = Math.min(max, v + 1); }
    else { l.to = v; if (l.from >= v) l.from = Math.max(0, v - 1); }
    if (l.to <= l.from) l.to = l.from + 0.1;
  });
}
// put the current values in (skips the box the user is typing in)
function syncProps(l) {
  const box = $('#layerProps');
  box.querySelectorAll('[data-k]').forEach((el) => {
    const k = el.dataset.k;
    if (el.type === 'checkbox') el.checked = !!l[k];
    else if (el.type === 'range') { setVal(el, Math.round(l[k] * 100)); const v = box.querySelector(`[data-v=${k}]`); if (v) v.textContent = `${Math.round(l[k] * 100)}%`; }
    else setVal(el, l[k]);
  });
  box.querySelectorAll('[data-pos]').forEach((el) => setVal(el, (l[el.dataset.pos] * 100).toFixed(1)));
  box.querySelectorAll('[data-t]').forEach((el) => setVal(el, (+l[el.dataset.t]).toFixed(2)));
}

export function render() {
  if (!app.project) return;
  if (app.session.selected !== null && !sel()) app.session.selected = null;   // e.g. after undo
  renderList();
  const l = sel(), box = $('#layerProps');
  box.classList.toggle('hidden', !l);
  if (!l) { box.innerHTML = ''; propsSig = ''; return; }
  // rebuild only when the set of fields changes; otherwise just refresh the values
  const sig = [l.id, l.type, l.effect, l.shape, l.borderOn, l.from != null].join('|');
  if (sig !== propsSig) { propsSig = sig; buildProps(l); }
  syncProps(l);
}

/** Every frame: boxes over the source (hide areas) and over the preview (shapes, images). */
export function frame(srcRect, pvRect) {
  const t = app.media.time, id = app.session.selected;
  const items = (type) => layers().filter((l) => l.visible && (type === 'hide') === (l.type === 'hide'))
    .map((l) => ({ id: l.id, name: l.name, x: l.x, y: l.y, w: l.w, h: l.h, dim: !activeAt(l, t, true) }));
  srcBoxes.place(srcRect); srcBoxes.sync(srcRect ? items('hide') : [], id);
  pvBoxes.place(pvRect); pvBoxes.sync(items('top'), id);
}
