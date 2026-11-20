// Step 4 – Export: quality, summary, export with progress, result player + download.
// Exporting again (with other settings) needs no new upload.

import { api } from '../api.js';
import { CFG, buildSpec } from '../project.js';
import { LAYOUTS } from '../layouts.js';
import { outSize } from '../preview.js';
import { fontsReady } from '../text.js';
import { $, fmtTime, toast } from '../ui.js';

let busy = false, waiting = false;
const exportsDone = [];   // this session's exports [{id, url, label}]

export function init(app) {
  const box = $('#qualityCards');
  box.innerHTML = Object.entries(CFG.quality).map(([k, q]) =>
    `<label class="qcard"><input type="radio" name="quality" value="${k}"><b>${q.label}</b><span>${q.hint}</span></label>`).join('');
  box.querySelectorAll('input').forEach((i) => i.addEventListener('change', () =>
    app.store.set((p) => { p.output.quality = i.value; })));

  $('#exportBtn').onclick = () => startExport(app);
  $('#againBtn').onclick = () => app.goto(3);
  // an export that was waiting for the upload starts by itself
  app.onUploaded = () => { if (waiting) { waiting = false; startExport(app); } };
}

/** Real export size in pixels, with the quality downscale (same as core.output_size()). */
function exportSize(app) {
  const p = app.project, i = app.videoInfo(), q = CFG.quality[p.output.quality];
  let [W, H] = outSize(p.output.format, i.width, i.height);
  if (q.max_short_side && Math.min(W, H) > q.max_short_side) {
    const k = q.max_short_side / Math.min(W, H), even = (n) => { n = Math.round(n); return n - (n % 2); };
    W = Math.max(2, even(W * k)); H = Math.max(2, even(H * k));
  }
  return [W, H];
}

function problems(app) {
  const p = app.project;
  if (p.end - p.start < 0.1) return 'The clip is too short. Go back to Moments.';
  return null;
}

async function startExport(app) {
  if (busy) return;
  const err = problems(app);
  if (err) return toast(err, 'err');
  if (app.session.upload.state !== 'done') {
    if (app.session.upload.state === 'error') return toast('The upload stopped. Go to step 1 and press "Retry upload".', 'err', 6000);
    waiting = !waiting;   // click again to cancel
    setStatus(waiting ? 'The export starts automatically when the upload is finished.' : '');
    app.render();
    return;
  }
  busy = true; app.render();
  setBar(0); setStatus('Starting…');
  try {
    await fontsReady();   // texts are measured with the real fonts, like the preview
    const i = app.videoInfo(), [FW, FH] = outSize(app.project.output.format, i.width, i.height);
    const spec = buildSpec(app.project, app.session.sourceId, FW, FH);
    const { id } = await api.render(spec);
    await poll(id);
    const url = api.downloadUrl(id);
    const p = app.project, [W, H] = exportSize(app);
    exportsDone.unshift({ id, url, label: `${CFG.formats[p.output.format].label} · ${CFG.quality[p.output.quality].label} · ${fmtTime(p.end - p.start)}`, size: `${W}×${H}` });
    setBar(100); setStatus('✅ Done');
    $('#outVideo').src = url;
    $('#dlBtn').href = url;
    toast('Your clip is ready', 'ok');
  } catch (e) {
    setStatus(`❌ ${e.message}`, true);
  } finally {
    busy = false; app.render();
  }
}

async function poll(id) {
  for (;;) {
    const j = await api.job(id);
    if (j.status === 'error') throw new Error(j.error || 'Export failed');
    if (j.status === 'done') return;
    setBar(j.progress);
    setStatus(j.status === 'queued' ? 'Waiting in the queue…' : `Exporting… ${j.progress.toFixed(0)}%`);
    await new Promise((r) => setTimeout(r, 700));
  }
}

const setBar = (pct) => { $('#exBar').classList.remove('hidden'); $('#exBar').querySelector('i').style.width = `${Math.min(100, pct)}%`; };
function setStatus(msg, err) { const s = $('#exStatus'); s.textContent = msg; s.style.color = err ? 'var(--err)' : ''; }

export function render(app) {
  const p = app.project; if (!p) return;
  for (const i of document.querySelectorAll('input[name=quality]')) i.checked = i.value === p.output.quality;
  const [W, H] = exportSize(app);
  const visible = p.layers.filter((l) => l.visible);
  const rows = [
    ['Clip', `${fmtTime(p.start)} → ${fmtTime(p.end)} (${fmtTime(p.end - p.start)})`],
    ['Size', `${CFG.formats[p.output.format].label} · ${W}×${H}`],
    ['Layout', p.layout ? LAYOUTS[p.layout.id].name : CFG.modes[p.reframe.mode]],
    ['Layers', visible.length ? `${visible.length}${p.layers.length > visible.length ? ` (+${p.layers.length - visible.length} hidden)` : ''}` : 'none'],
    ['Texts', (p.texts || []).filter((t) => t.visible).length || 'none'],
    ['Captions', p.captions?.visible && p.captions.chunks.length ? `${p.captions.chunks.length} (${p.captions.style.preset || 'custom'})` : 'none'],
    ['Logo / frame', [p.logo && 'logo', p.frame && 'frame'].filter(Boolean).join(' + ') || 'none'],
    ['Audio', p.mute ? 'removed' : 'kept'],
  ];
  $('#summary').innerHTML = rows.map(([k]) => `<dt>${k}</dt><dd></dd>`).join('');
  [...$('#summary').querySelectorAll('dd')].forEach((dd, n) => { dd.textContent = rows[n][1]; });

  const u = app.session.upload.state;
  const btn = $('#exportBtn');
  btn.disabled = busy;
  btn.textContent = busy ? 'Exporting…' : u !== 'done' && u !== 'error'
    ? (waiting ? `Waiting for upload (${Math.floor(app.session.upload.sent / (app.session.upload.total || 1) * 100)}%) · click to cancel`
      : 'Export when the upload is finished') : 'Export clip';

  $('#resultEmpty').classList.toggle('hidden', exportsDone.length > 0);
  $('#resultBox').classList.toggle('hidden', !exportsDone.length);
  $('#exportsCard').classList.toggle('hidden', exportsDone.length < 2);
  const list = $('#exportsList');
  list.innerHTML = '';
  exportsDone.forEach((x, n) => {
    const row = document.createElement('div');
    row.className = 'export-item' + (n === 0 ? ' cur' : '');
    row.innerHTML = `<span style="flex:1"></span><span class="muted small"></span><a class="btn sm" download>⬇</a>`;
    row.firstChild.textContent = x.label; row.children[1].textContent = x.size; row.lastChild.href = x.url;
    list.appendChild(row);
  });
}

export function footer(app) {
  return app.session.upload.state === 'done' ? 'Export as often as you like — the video stays on the server for 24 h.'
    : 'The upload is still running.';
}
