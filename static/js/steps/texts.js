// Text tab: add / style / move text blocks. Burned in with libass on export (see static/js/text.js
// for the shared layout maths). Every change goes through app.store.set() -> undo + autosave.

import { Boxes } from '../boxes.js';
import { openEmojiPicker } from '../emoji.js';
import { CFG } from '../project.js';
import { outSize } from '../preview.js';
import { DEFAULT_FONT, FONTS, hasEmoji, isDevanagari, stripEmoji, textBox } from '../text.js';
import { $, clamp, setVal, toast } from '../ui.js';
import { addEmoji } from './layers.js';

let app = null, boxes = null, dragStart = null, propsSig = '';

const texts = () => app.project?.texts || [];
const byId = (id) => texts().find((t) => t.id === id);
const sel = () => byId(app.session.selText);
const outWH = () => { const i = app.videoInfo(); return outSize(app.project.output.format, i.width, i.height); };

// The starting look of a new text. Sizes are px on the full-size output (1080 wide for 9:16).
export const BASE = {
  name: 'Text', visible: true, text: 'Your text', font: '', size: 72, color: '#ffffff', uppercase: false,
  outline_color: '#000000', outline_width: 6, shadowOn: true, shadow_color: '#000000', shadow_opacity: 0.6, shadow_distance: 6,
  align: 'center', letter_spacing: 0, line_height: 1.1, max_width: 0.9,
  boxOn: false, box_color: '#000000', box_opacity: 0.6, box_padding: 24, box_radius: 0.3,
  ax: 0.5, y: 0.4, from: null, to: null, anim_in: 'none', anim_out: 'none',
};
export const PRESETS = {
  hook: { name: 'Hook title', text: 'Wait for it…', font: 'montserrat-900', size: 84, uppercase: true, outline_width: 0,
          shadowOn: false, boxOn: true, box_color: '#ff3d6e', box_opacity: 0.95, box_padding: 28, box_radius: 0.35,
          max_width: 0.86, ax: 0.5, y: 0.1, anim_in: 'pop' },
  label: { name: 'Label', text: 'Label', font: 'poppins-700', size: 48, color: '#111111', outline_width: 0, shadowOn: false,
           boxOn: true, box_color: '#ffffff', box_opacity: 1, box_padding: 16, box_radius: 1, max_width: 0.6, ax: 0.5, y: 0.46 },
  lower: { name: 'Lower third', text: 'Your Name\nYour channel', font: 'poppins-800', size: 56, align: 'left', outline_width: 0,
           shadowOn: false, boxOn: true, box_color: '#000000', box_opacity: 0.65, box_padding: 22, box_radius: 0.2,
           line_height: 1.15, max_width: 0.7, ax: 0.06, y: 0.76, anim_in: 'slide', anim_out: 'fade' },
};

export function select(id) {
  app.session.selText = id;
  if (id !== null) { app.session.selected = null; app.session.selRegion = null; app.session.tab = 'text'; }   // one selection at a time
  propsSig = '';
  app.render();
}

export function init(a) {
  app = a;
  boxes = new Boxes($('#pvOv'), { onSelect: select, onDrag: drag });
  $('#addText').onclick = () => addText({});
  for (const b of document.querySelectorAll('[data-preset]')) b.onclick = () => addText(PRESETS[b.dataset.preset]);
  $('#addEmojiT').onclick = (e) => openEmojiPicker(e.currentTarget, (em) => addEmoji(em, sel() ? textBox(sel(), ...outWH()) : null));
  $('#resetTexts').onclick = () => {
    if (!texts().length) return;
    app.store.set((p) => { p.texts = []; });
    app.session.selText = null;
    toast('All texts removed. Press Ctrl+Z to undo.', 'info');
  };
}

function addText(preset) {
  if (texts().length >= CFG.text.max_texts) return toast(`Max ${CFG.text.max_texts} texts`, 'warn');
  let id;
  app.store.set((p) => {
    p.texts ||= [];
    id = p.nextLayerId++;
    const n = p.texts.length + 1;
    const t = { ...BASE, font: DEFAULT_FONT, ...preset, id };
    t.name = preset.name ? preset.name : `Text ${n}`;
    p.texts.push(t);
  });
  select(id);
  // put the cursor in the text box right away, so typing goes into the text
  // (and not to the button that was just clicked – Space would press it again)
  const ta = $('#textProps textarea');
  ta?.focus(); ta?.select();
}
function update(id, fn, key) {
  app.store.set((p) => { const t = p.texts.find((x) => x.id === id); if (t) fn(t, p); }, { key });
}
function removeText(id) {
  app.store.set((p) => { p.texts = p.texts.filter((x) => x.id !== id); });
  if (app.session.selText === id) app.session.selText = null;
}
function moveText(id, dir) {
  app.store.set((p) => {
    const i = p.texts.findIndex((t) => t.id === id), j = i + dir;
    if (i >= 0 && j >= 0 && j < p.texts.length) [p.texts[i], p.texts[j]] = [p.texts[j], p.texts[i]];
  });
}

/* ---- drag = move, corner = font size ---- */
function drag(id, dx, dy, { resize, gesture, first }) {
  const t = byId(id); if (!t) return;
  const [W, H] = outWH();
  if (first) { dragStart = { ax: t.ax, y: t.y, size: t.size, w: textBox(t, W, H).w }; return; }
  const s = dragStart;
  update(id, (x) => {
    if (resize) {
      // grow the font by how much wider the box got (anchor stays in place)
      const k = Math.max(0.05, (s.w + dx * (x.align === 'center' ? 2 : 1)) / s.w);
      x.size = Math.round(clamp(s.size * k, CFG.text.size_min, CFG.text.size_max));
    } else {
      x.ax = clamp(s.ax + dx, -0.2, 1.2); x.y = clamp(s.y + dy, -0.2, 1.1);
    }
  }, gesture);
}

/* ---- keyboard ---- */
export function onKey(e) {
  const t = sel();
  if (e.key === 'Escape' && app.session.selText !== null) { select(null); return true; }
  if (!t) return false;
  if (e.key === 'Delete') { e.preventDefault(); removeText(t.id); return true; }
  const step = e.shiftKey ? 0.05 : 0.01;
  const d = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key];
  if (!d) return false;
  e.preventDefault();
  update(t.id, (x) => { x.ax = clamp(x.ax + d[0], -0.2, 1.2); x.y = clamp(x.y + d[1], -0.2, 1.1); }, `tnudge:${t.id}`);
  return true;
}

/* ---- list ---- */
function renderList() {
  const list = $('#textList'), all = texts(), n = all.length;
  list.innerHTML = '';
  if (!n) list.innerHTML = '<div class="empty">No text yet. Add a hook title, a label or your own text.</div>';
  [...all].reverse().forEach((t, k) => {
    const row = document.createElement('div');
    row.className = 'lrow' + (t.id === app.session.selText ? ' sel' : '');
    row.innerHTML = `<span class="ic">T</span><span class="nm"></span><span class="tm"></span>
      <button class="btn eye${t.visible ? '' : ' off'}" title="${t.visible ? 'Hide' : 'Show'} (hidden texts are not exported)" aria-label="Show or hide">👁</button>
      <button class="btn" title="Move up" aria-label="Move up" ${k === 0 ? 'disabled' : ''}>↑</button>
      <button class="btn" title="Move down" aria-label="Move down" ${k === n - 1 ? 'disabled' : ''}>↓</button>
      <button class="btn" title="Remove (Del)" aria-label="Remove">✕</button>`;
    // show the start of the text itself (more useful than "Text 3")
    row.querySelector('.nm').textContent = (t.text || '').split('\n')[0].slice(0, 40) || t.name;
    if (t.from != null) row.querySelector('.tm').textContent = '⏱';
    const [eye, up, down, del] = row.querySelectorAll('button');
    row.onclick = () => select(t.id);
    eye.onclick = (e) => { e.stopPropagation(); update(t.id, (x) => { x.visible = !x.visible; }); };
    up.onclick = (e) => { e.stopPropagation(); moveText(t.id, +1); };
    down.onclick = (e) => { e.stopPropagation(); moveText(t.id, -1); };
    del.onclick = (e) => { e.stopPropagation(); removeText(t.id); };
    list.appendChild(row);
  });
  $('#textCount').textContent = n ? `${n}` : '';
  $('#addText').disabled = n >= CFG.text.max_texts;
}

/* ---- properties ---- */
function buildProps(t) {
  const T = CFG.text, box = $('#textProps');
  const opts = (o, v) => Object.entries(o).map(([k, l]) => `<option value="${k}"${k === v ? ' selected' : ''}>${l}</option>`).join('');
  const fonts = Object.fromEntries(Object.values(FONTS).map((f) => [f.id, f.label]));
  const num = (k, min, max, step = 1) => `<input data-k="${k}" type="number" min="${min}" max="${max}" step="${step}">`;
  const pct = (k, label) => `<label class="lbl">${label} <span class="val" data-v="${k}"></span></label><input data-k="${k}" data-pct type="range" min="0" max="100">`;
  const seg = (k, o) => `<div class="seg">${Object.entries(o).map(([v, l]) => `<label><input type="radio" name="t_${k}" data-k="${k}" value="${v}">${l}</label>`).join('')}</div>`;
  let h = `
    <div class="field"><label class="lbl" for="tText">Text <span class="val muted">Enter = new line</span></label>
      <textarea id="tText" class="txt" data-k="text" maxlength="600" spellcheck="true"></textarea>
      <div class="notice warn hidden" id="tWarn" style="margin-top:6px"></div></div>
    <div class="field grid2">
      <div><label class="lbl">Font</label><select data-k="font">${opts(fonts, t.font)}</select></div>
      <div><label class="lbl">Size (px)</label>${num('size', T.size_min, T.size_max)}</div>
    </div>
    <div class="field inline">
      <div><label class="lbl">Colour</label><input data-k="color" type="color"></div>
      <label class="check" style="margin-top:18px"><input data-k="uppercase" type="checkbox"> UPPERCASE</label>
    </div>
    <div class="field"><span class="lbl">Align</span>${seg('align', { left: '⟸ Left', center: 'Centre', right: 'Right ⟹' })}</div>

    <div class="subhead">Outline &amp; shadow</div>
    <div class="field grid2">
      <div><label class="lbl">Outline colour</label><input data-k="outline_color" type="color"></div>
      <div><label class="lbl">Outline width (px)</label>${num('outline_width', 0, T.outline_max)}</div>
    </div>
    <div class="field"><label class="check"><input data-k="shadowOn" type="checkbox"> Shadow</label>`;
  if (t.shadowOn) h += `<div class="grid2" style="margin-top:8px">
      <div><label class="lbl">Colour</label><input data-k="shadow_color" type="color"></div>
      <div><label class="lbl">Distance (px)</label>${num('shadow_distance', 0, T.shadow_max)}</div>
      <div style="grid-column:1/-1">${pct('shadow_opacity', 'Shadow opacity')}</div></div>`;
  h += `</div>
    <div class="subhead">Background box</div>
    <div class="field"><label class="check"><input data-k="boxOn" type="checkbox"> Box behind the text</label>`;
  if (t.boxOn) h += `<div class="grid2" style="margin-top:8px">
      <div><label class="lbl">Colour</label><input data-k="box_color" type="color"></div>
      <div><label class="lbl">Padding (px)</label>${num('box_padding', 0, T.padding_max)}</div>
      <div>${pct('box_opacity', 'Opacity')}</div><div>${pct('box_radius', 'Rounded corners')}</div></div>`;
  h += `</div>
    <div class="subhead">Spacing</div>
    <div class="field grid2">
      <div><label class="lbl">Letter spacing (px)</label>${num('letter_spacing', T.letter_spacing_min, T.letter_spacing_max)}</div>
      <div><label class="lbl">Line height</label>${num('line_height', T.line_height_min, T.line_height_max, 0.05)}</div>
    </div>
    <div class="field">${pct('max_width', 'Max width (text wraps after this)')}</div>

    <div class="subhead">Position &amp; time</div>
    <div class="field grid2">
      <div><label class="lbl">X (%)</label><input data-pos="ax" type="number" step="0.5" min="-20" max="120"></div>
      <div><label class="lbl">Y (%)</label><input data-pos="y" type="number" step="0.5" min="-20" max="110"></div>
    </div>`;
  const ranged = t.from != null;
  h += `<div class="field"><span class="lbl">Show</span>
    <div class="seg"><label><input type="radio" name="tt" value="all"${ranged ? '' : ' checked'}>Whole clip</label>
    <label><input type="radio" name="tt" value="range"${ranged ? ' checked' : ''}>From – To</label></div>`;
  if (ranged) h += `<div class="grid2" style="margin-top:8px">
      <div><label class="lbl">From (sec)</label><input data-t="from" type="number" min="0" step="0.1">
        <button class="btn sm block" data-set="from" style="margin-top:4px">Set from here</button></div>
      <div><label class="lbl">To (sec)</label><input data-t="to" type="number" min="0" step="0.1">
        <button class="btn sm block" data-set="to" style="margin-top:4px">Set to here</button></div></div>`;
  h += `</div>
    <div class="field grid2">
      <div><label class="lbl">Animation in</label><select data-k="anim_in">${opts(T.anims, t.anim_in)}</select></div>
      <div><label class="lbl">Animation out</label><select data-k="anim_out">${opts(T.anims, t.anim_out)}</select></div>
    </div>`;
  box.innerHTML = h;

  box.querySelectorAll('[data-k]').forEach((el) => {
    const k = el.dataset.k;
    const live = el.type === 'range' || el.type === 'color' || el.tagName === 'TEXTAREA';
    el.addEventListener(live ? 'input' : 'change', () => {
      let v;
      if (el.type === 'checkbox') v = el.checked;
      else if (el.type === 'radio') { if (!el.checked) return; v = el.value; }
      else if (el.type === 'range') v = el.value / 100;
      else if (el.type === 'number') v = clamp(+el.value || 0, +el.min, +el.max);
      else v = el.value;
      if (k === 'text' && hasEmoji(v)) {
        // libass can't draw colour emoji -> take them out and point to the sticker button
        const pos = el.selectionStart;
        v = stripEmoji(v); el.value = v; el.setSelectionRange(pos - 2, pos - 2);
        toast('Emoji can’t be inside text in the video. Use “😀 Emoji” to add it as a sticker.', 'warn', 5000);
      }
      if (k === 'max_width') v = Math.max(0.2, v);
      update(t.id, (x) => { x[k] = v; }, `tprop:${t.id}:${k}`);
    });
  });
  box.querySelectorAll('[data-pos]').forEach((el) => el.addEventListener('change', () => {
    const k = el.dataset.pos;
    update(t.id, (x) => { x[k] = clamp((+el.value || 0) / 100, -0.2, 1.2); });
  }));
  box.querySelectorAll('input[name=tt]').forEach((el) => el.addEventListener('change', () => {
    const p = app.project;
    update(t.id, (x) => { if (el.value === 'all') x.from = x.to = null; else { x.from = +p.start.toFixed(2); x.to = +p.end.toFixed(2); } });
  }));
  box.querySelectorAll('[data-t]').forEach((el) => el.addEventListener('change', () => setTime(t.id, el.dataset.t, +el.value)));
  box.querySelectorAll('[data-set]').forEach((el) => el.addEventListener('click', () => setTime(t.id, el.dataset.set, app.media.time)));
}
function setTime(id, which, v) {
  const max = app.videoInfo().duration || 1e6;
  v = clamp(+v || 0, 0, max);
  update(id, (t) => {
    if (which === 'from') { t.from = v; if (t.to <= v) t.to = Math.min(max, v + 1); }
    else { t.to = v; if (t.from >= v) t.from = Math.max(0, v - 1); }
    if (t.to <= t.from) t.to = t.from + 0.1;
  });
}
function syncProps(t) {
  const box = $('#textProps');
  box.querySelectorAll('[data-k]').forEach((el) => {
    const k = el.dataset.k;
    if (el.type === 'checkbox') el.checked = !!t[k];
    else if (el.type === 'radio') el.checked = el.value === t[k];
    else if (el.type === 'range') { setVal(el, Math.round(t[k] * 100)); const v = box.querySelector(`[data-v=${k}]`); if (v) v.textContent = `${Math.round(t[k] * 100)}%`; }
    else setVal(el, t[k]);
  });
  box.querySelectorAll('[data-pos]').forEach((el) => setVal(el, (t[el.dataset.pos] * 100).toFixed(1)));
  box.querySelectorAll('[data-t]').forEach((el) => setVal(el, (+t[el.dataset.t]).toFixed(2)));
  // Hindi needs the Devanagari font
  const warn = $('#tWarn'), f = FONTS[t.font];
  const needHindi = isDevanagari(t.text || '') && f && !f.scripts.includes('devanagari');
  warn.classList.toggle('hidden', !needHindi);
  if (needHindi) {
    warn.innerHTML = 'This font has no Hindi letters. <button class="btn sm" id="tHindi">Use Noto Sans Devanagari</button>';
    $('#tHindi').onclick = () => update(t.id, (x) => { x.font = Object.values(FONTS).find((ff) => ff.scripts.includes('devanagari')).id; });
  }
}

export function render() {
  if (!app.project) return;
  if (app.session.selText !== null && !sel()) app.session.selText = null;
  renderList();
  const t = sel(), box = $('#textProps');
  box.classList.toggle('hidden', !t);
  if (!t) { box.innerHTML = ''; propsSig = ''; return; }
  const sig = [t.id, t.shadowOn, t.boxOn, t.from != null].join('|');
  if (sig !== propsSig) { propsSig = sig; buildProps(t); }
  syncProps(t);
}

/** Every frame: the draggable boxes of the texts on the preview. */
export function frame(pvRect) {
  if (!app.project) return;
  const [W, H] = outWH(), time = app.media.time, p = app.project;
  const items = texts().filter((t) => t.visible).map((t) => {
    const b = textBox(t, W, H);
    const on = (t.from == null || time >= t.from) && (t.to == null || time <= t.to);
    return { id: t.id, name: (t.text || '').split('\n')[0].slice(0, 24) || t.name, ...b, dim: !on || time > p.end };
  });
  boxes.place(pvRect);
  boxes.sync(items, app.session.selText);
}
