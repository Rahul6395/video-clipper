// Step 3 – Adjust: source player (left) · output preview with its own play/pause (centre) ·
// tabs Framing / Layers / Text / Captions (right). With Auto Clips: the Clips bar on top (clipsbar.js).

import { api } from '../api.js';
import { CFG, framingDefaults } from '../project.js';
import { Preview, outSize, primeAsset } from '../preview.js';
import { $, $$, buildSeg, fmtTime, setSeg, setVal, toast } from '../ui.js';
import { follow as followMoments } from '../moments-ai.js';
import * as captionsTab from './captions.js';
import * as clipsBar from './clipsbar.js';
import * as hookBox from './hook.js';
import * as framingTab from './framing.js';
import * as layersTab from './layers.js';
import * as overlayLib from './overlays.js';
import * as textsTab from './texts.js';
import { setEnd, setStart } from './moments.js';

let preview = null;

export function init(app) {
  preview = new Preview($('#pv'));
  framingTab.init(app);   // created first, so its big region boxes sit under the hide-area boxes
  layersTab.init(app);
  textsTab.init(app);
  captionsTab.init(app);
  overlayLib.init();
  clipsBar.init(app);
  hookBox.init(app);

  // tabs
  for (const t of $$('.tab')) t.addEventListener('click', () => { app.session.tab = t.dataset.tab; app.render(); });
  app.session.tab = 'framing';

  // ---- Framing tab
  const set = (fn, key) => app.store.set(fn, { key });
  buildSeg($('#fmtSeg'), 'format', Object.fromEntries(Object.entries(CFG.formats).map(([k, v]) => [k, v.label])), (v) => set((p) => {
    p.output.format = v;
    const i = app.videoInfo(), [W, H] = outSize(v, i.width, i.height);
    layersTab.refitImages(p, W, H);   // images keep their shape on the new canvas
    framingTab.onFormatChange(p);     // a layout that exists for this size, crops in the new slot shapes
  }));
  $('#logoPos').innerHTML = Object.entries(CFG.logo_positions).map(([k, v]) => `<option value="${k}">${v}</option>`).join('');
  $('#logoPos').addEventListener('change', (e) => set((p) => { p.logo.pos = e.target.value; }));
  $('#logoOp').addEventListener('input', (e) => set((p) => { p.logo.opacity = e.target.value / 100; }, 'logoOp'));
  $('#logoSize').addEventListener('input', (e) => set((p) => { p.logo.size = e.target.value / 100; }, 'logoSize'));
  $('#mute').addEventListener('change', (e) => set((p) => { p.mute = e.target.checked; }));
  $('#resetFraming').onclick = () => {
    const i = app.videoInfo();
    set((p) => {
      framingDefaults(p); const [W, H] = outSize(p.output.format, i.width, i.height); layersTab.refitImages(p, W, H);
    });
    app.session.selRegion = null;
    toast('Framing reset. Press Ctrl+Z to undo.', 'info');
  };
  assetPicker(app, $('#logoRow'), 'logo', 'No logo', (p, a) => {
    p.logo = { asset_id: a.asset_id, name: a.filename, ...(p.logo ? { pos: p.logo.pos, size: p.logo.size, opacity: p.logo.opacity } : CFG.defaults.logo) };
  });
  assetPicker(app, $('#frameRow'), 'frame', 'No frame', (p, a) => { p.frame = { asset_id: a.asset_id, name: a.filename }; });

  // ---- preview player: plays only the clip
  $('#pvPlay').onclick = () => togglePreview(app);
  $('#pvScrub').addEventListener('input', (e) => { app.media.pause(); app.media.seek(app.project.start + +e.target.value); });
}

/** A "Choose / ✕" row for the logo or the frame. The file is uploaded once and used by id. */
function assetPicker(app, row, key, emptyText, apply) {
  row.innerHTML = `<div class="thumb"></div><span class="name"></span>
    <label class="btn sm">Choose<input type="file" accept="image/png,image/jpeg,image/webp" hidden></label>
    <button class="btn sm" title="Remove" aria-label="Remove">✕</button>`;
  row.dataset.empty = emptyText;
  const input = row.querySelector('input');
  input.addEventListener('change', async () => {
    const f = input.files[0]; input.value = '';
    if (!f) return;
    if (f.size > CFG.limits.max_image_mb * 1024 * 1024) return toast(`Image is larger than ${CFG.limits.max_image_mb} MB`, 'err');
    try {
      const a = await api.uploadAsset(f);
      const img = new Image(); img.src = URL.createObjectURL(f); primeAsset(a.asset_id, img);
      app.store.set((p) => apply(p, a));
    } catch (e) { toast(e.message, 'err', 6000); }
  });
  row.querySelector('button').onclick = () => app.store.set((p) => { p[key] = null; });
}
function renderAsset(row, item) {
  row.querySelector('.thumb').style.backgroundImage = item ? `url(${api.assetUrl(item.asset_id)})` : '';
  row.querySelector('.name').textContent = item ? item.name : row.dataset.empty;
  row.querySelector('button').classList.toggle('hidden', !item);
}

function togglePreview(app) {
  const p = app.project, m = app.media;
  if (!m.paused) { m.pause(); return; }
  if (m.time < p.start || m.time >= p.end - 0.05) m.seek(p.start);
  app.session.stopAtEnd = true;
  m.play();
}

export function render(app) {
  if ($('#stage').parentElement !== $('#stageSlot3')) $('#stageSlot3').appendChild($('#stage'));
  const p = app.project; if (!p) return;
  followMoments();   // titles / hooks / transcript for the Clips bar, also after a reload on this step
  clipsBar.render();
  const tab = app.session.tab;
  for (const t of $$('.tab')) t.setAttribute('aria-selected', String(t.dataset.tab === tab));
  for (const panel of $$('.tab-panel')) panel.classList.toggle('hidden', panel.dataset.panel !== tab);

  // framing
  setSeg($('#fmtSeg'), p.output.format);
  framingTab.render();
  renderAsset($('#logoRow'), p.logo);
  renderAsset($('#frameRow'), p.frame);
  $('#logoOpts').classList.toggle('hidden', !p.logo);
  if (p.logo) {
    setVal($('#logoPos'), p.logo.pos);
    setVal($('#logoOp'), Math.round(p.logo.opacity * 100)); $('#logoOpVal').textContent = `${Math.round(p.logo.opacity * 100)}%`;
    setVal($('#logoSize'), Math.round(p.logo.size * 100)); $('#logoSizeVal').textContent = `${Math.round(p.logo.size * 100)}% of width`;
  }
  $('#mute').checked = p.mute;
  const i = app.videoInfo(), [W, H] = outSize(p.output.format, i.width, i.height);
  $('#pvSize').textContent = `${W}×${H}`;
  layersTab.render();
  textsTab.render();
  if (tab === 'text') hookBox.render();
  if (tab === 'captions') captionsTab.render();
}

export function frame(app) {
  const p = app.project, m = app.media;
  if (!p) return;
  const i = app.videoInfo();
  preview.draw(p, m.drawable, i.width, i.height, m.time, !m.paused);   // animations play while playing
  // clip-relative player bar: 0:00 / 0:21
  const len = p.end - p.start, rel = Math.min(len, Math.max(0, m.time - p.start));
  const scrub = $('#pvScrub');
  scrub.max = len.toFixed(2);
  if (document.activeElement !== scrub) scrub.value = rel.toFixed(2);
  $('#pvTime').textContent = `${fmtTime(rel, false)} / ${fmtTime(len, false)}`;
  $('#pvPlay').textContent = m.paused ? '▶' : '❚❚';
  // boxes: source picture rect (object-fit: contain) and the preview canvas rect
  const cv = $('#pv'), pvRect = { x: cv.offsetLeft, y: cv.offsetTop, w: cv.clientWidth, h: cv.clientHeight };
  framingTab.frame(m.pictureRect(), pvRect);
  layersTab.frame(m.pictureRect(), pvRect);
  textsTab.frame(pvRect);
  captionsTab.frame(pvRect);
}

export function onKey(e, app) {
  // Delete / arrows / Esc act on the selected slot crop, text or layer
  if (app.session.selRegion !== null && framingTab.onKey(e)) return;
  if (app.session.selText !== null || app.session.tab === 'text') {
    if (textsTab.onKey(e)) return;
  }
  if (app.session.tab === 'layers' || app.session.selected !== null) {
    if (layersTab.onKey(e)) return;
  }
  if (e.key === ' ') {
    if (/BUTTON|VIDEO|A/.test(document.activeElement.tagName)) return;
    e.preventDefault(); togglePreview(app);
  } else if (e.key === 'i' || e.key === 'I') setStart(app, app.media.time);
  else if (e.key === 'o' || e.key === 'O') setEnd(app, app.media.time);
}

export function footer() {
  return 'Changes are saved automatically · Ctrl+Z to undo';
}
