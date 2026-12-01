// Step 4 – Export: quality, summary, export with progress, result player + download.
// Exporting again (with other settings) needs no new upload.
// With Auto Clips: "Export all accepted" = one render job per clip (POST /api/exports/batch),
// a progress list, one download per clip and "Download all" as a ZIP.

import { api } from '../api.js';
import { clipIds, clipTitle, projectFor } from '../clips.js';
import { follow as followMoments } from '../moments-ai.js';
import { CFG, buildSpec } from '../project.js';
import { LAYOUTS } from '../layouts.js';
import { outSize } from '../preview.js';
import { fontsReady } from '../text.js';
import { $, fmtTime, toast } from '../ui.js';

let busy = false, waiting = false;
let batch = null, batchBusy = false, batchSig = '';   // the last "Export all" of this session
const exportsDone = [];   // this session's exports [{id, url, label, size, sig}]
// sig = the exact RenderSpec an export was made from. The Result player only shows an export whose
// sig matches the current settings, so after changing the clip / hook / look (e.g. on Publish)
// the old video is not shown as if it were the current one.

function currentSpec(app) {
  const i = app.videoInfo(), [FW, FH] = outSize(app.project.output.format, i.width, i.height);
  return buildSpec({ ...app.project, coverClip: app.project.clips?.active }, app.session.sourceId, FW, FH);
}
const batchSigOf = (body) => JSON.stringify(body.clips);

export function init(app) {
  const box = $('#qualityCards');
  box.innerHTML = Object.entries(CFG.quality).map(([k, q]) =>
    `<label class="qcard"><input type="radio" name="quality" value="${k}"><b>${q.label}</b><span>${q.hint}</span></label>`).join('');
  box.querySelectorAll('input').forEach((i) => i.addEventListener('change', () =>
    app.store.set((p) => { p.output.quality = i.value; })));

  $('#exportBtn').onclick = () => startExport(app);
  $('#exportAllBtn').onclick = () => exportAll(app);
  $('#coverOn').addEventListener('change', (e) => app.store.set((p) => { p.coverFrame = e.target.checked; }));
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
    const spec = currentSpec(app), sig = JSON.stringify(spec);
    const p = app.project, [W, H] = exportSize(app);
    const clip = p.clips?.active ? `${clipTitle(p.clips.active)} · ` : '';
    const label = `${clip}${CFG.formats[p.output.format].label} · ${CFG.quality[p.output.quality].label} · ${fmtTime(p.end - p.start)}`;
    const { id } = await api.render(spec);
    await poll(id);
    const url = api.downloadUrl(id);
    exportsDone.unshift({ id, url, label, size: `${W}×${H}`, sig });
    setBar(100); setStatus('✅ Done');
    toast('Your clip is ready', 'ok');
  } catch (e) {
    setStatus(`❌ ${e.message}`, true);
  } finally {
    busy = false; app.render();
  }
}

/** One RenderSpec per clip (each with its own look and times), measured with the real fonts. */
export function batchBody(app) {
  const p = app.project, i = app.videoInfo();
  return {
    source_id: app.session.sourceId,
    clips: clipIds(p).map((id) => {
      const q = projectFor(p, id);
      q.output = { ...q.output, quality: p.output.quality };   // the quality chosen here is for every clip
      q.coverClip = id;                                        // its own thumbnail as the cover (if switched on)
      const [FW, FH] = outSize(q.output.format, i.width, i.height);
      return { clip_id: id, title: clipTitle(id), spec: buildSpec(q, app.session.sourceId, FW, FH) };
    }),
  };
}

async function exportAll(app) {
  if (batchBusy) return;
  const u = app.session.upload.state;
  if (u !== 'done') return toast(u === 'error' ? 'The upload stopped. Go to step 1 and press "Retry upload".'
    : 'Wait until the upload is finished.', 'err', 6000);
  batchBusy = true; batch = null; batchSig = ''; app.render();
  setBatchStatus('Starting…');
  try {
    await fontsReady();
    const body = batchBody(app);
    batch = await api.exportBatch(body);
    batch.sig = batchSigOf(body);
    app.render();
    while (batch.status === 'running') {
      await new Promise((r) => setTimeout(r, 800));
      batch = { ...(await api.batch(batch.id)), sig: batch.sig };
      app.render();
    }
    const msg = batch.status === 'done' ? `✅ ${batch.total} clips ready`
      : batch.status === 'partial' ? `⚠ ${batch.done} of ${batch.total} clips ready, ${batch.failed} failed` : '❌ No clip could be made';
    setBatchStatus(msg, batch.status === 'error');
    toast(msg, batch.status === 'done' ? 'ok' : 'warn');
  } catch (e) {
    setBatchStatus(`❌ ${e.message}`, true);
    toast(e.message, 'err', 7000);
  } finally {
    batchBusy = false; app.render();
  }
}
function setBatchStatus(msg, err) { const s = $('#batchStatus'); s.textContent = msg; s.style.color = err ? 'var(--err)' : ''; }

function renderBatch(app) {
  const p = app.project, ids = clipIds(p);
  $('#batchCard').classList.toggle('hidden', !ids.length);
  if (!ids.length) return;
  const total = ids.reduce((s, id) => s + p.moments.items[id].end - p.moments.items[id].start, 0);
  $('#batchInfo').textContent = `${ids.length} clip${ids.length === 1 ? '' : 's'} · ${fmtTime(total)}`;
  const btn = $('#exportAllBtn');
  btn.disabled = batchBusy;
  btn.textContent = batchBusy ? 'Exporting all…' : `Export all accepted (${ids.length})`;
  $('#batchBar').classList.toggle('hidden', !batch);
  if (batch) {
    $('#batchBar').querySelector('i').style.width = `${Math.min(100, batch.progress)}%`;
    if (batch.status === 'running') setBatchStatus(`Exporting… ${batch.done} of ${batch.total} done (${batch.progress.toFixed(0)}%)`);
    else if (!batchBusy) {
      // the clips were changed after this "Export all": its files are still downloadable, but say they are old
      let stale = false;
      try { stale = batchSigOf(batchBody(app)) !== batch.sig; } catch { stale = true; }
      $('#batchStale').classList.toggle('hidden', !stale);
    }
  }
  if (!batch || batchBusy) $('#batchStale').classList.add('hidden');
  $('#zipBtn').classList.toggle('hidden', !batch?.zip_url);
  if (batch?.zip_url) $('#zipBtn').href = batch.zip_url;
  const sig = JSON.stringify(batch?.items?.map((x) => [x.status, Math.round(x.progress), x.url]) || []);
  if (sig === batchSig) return;
  batchSig = sig;
  const list = $('#batchList');
  list.innerHTML = '';
  for (const x of batch?.items || []) {
    const row = document.createElement('div');
    row.className = 'batch-item' + (x.status === 'error' ? ' err' : '');
    row.dataset.status = x.status;
    row.innerHTML = '<span class="name"></span><span class="st muted small"></span><a class="btn sm" download>⬇</a><div class="bar"><i></i></div>';
    row.querySelector('.name').textContent = x.name;
    row.querySelector('.name').title = `${x.title}
${fmtTime(x.start)} → ${fmtTime(x.end)}`;
    row.querySelector('.st').textContent = x.status === 'done' ? `✓ ${fmtTime(x.end - x.start)}`
      : x.status === 'error' ? `✕ ${x.error || 'failed'}` : x.status === 'queued' ? 'waiting…' : `${x.progress.toFixed(0)}%`;
    const a = row.querySelector('a');
    if (x.url) { a.href = x.url; a.setAttribute('aria-label', `Download ${x.name}`); } else a.classList.add('hidden');
    row.querySelector('.bar i').style.width = `${x.status === 'done' ? 100 : x.progress}%`;
    list.appendChild(row);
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
  followMoments();
  renderBatch(app);
  $('#coverRow').classList.toggle('hidden', !clipIds(p).length);
  $('#coverOn').checked = !!p.coverFrame;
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
      : 'Export when the upload is finished') : clipIds(p).length ? 'Export only this clip' : 'Export clip';

  // the Result shows only an export made with exactly the current settings
  let sig = '';
  try { sig = JSON.stringify(currentSpec(app)); } catch { /* not ready yet */ }
  const cur = exportsDone.find((x) => x.sig === sig) || null;
  const stale = !cur && exportsDone.length > 0;
  $('#resultEmpty').classList.toggle('hidden', !!cur);
  $('#resultEmpty').textContent = stale
    ? 'The settings changed since your last export (clip, hook, look…). Press Export to make this version — your earlier exports are listed below.'
    : 'Your exported clip will appear here. You can go back, change anything and export again — no new upload needed.';
  $('#resultBox').classList.toggle('hidden', !cur);
  const vid = $('#outVideo');
  if (cur) {
    if (vid.getAttribute('src') !== cur.url) { vid.src = cur.url; $('#dlBtn').href = cur.url; }
  } else if (vid.getAttribute('src')) {
    vid.pause(); vid.removeAttribute('src'); vid.load(); $('#dlBtn').removeAttribute('href');
  }
  $('#exportsCard').classList.toggle('hidden', cur ? exportsDone.length < 2 : !exportsDone.length);
  if (!busy && stale && $('#exStatus').textContent.startsWith('✅')) setStatus('');
  const list = $('#exportsList');
  list.innerHTML = '';
  exportsDone.forEach((x) => {
    const row = document.createElement('div');
    row.className = 'export-item' + (x === cur ? ' cur' : '');
    row.innerHTML = `<span style="flex:1"></span><span class="muted small"></span><a class="btn sm" download>⬇</a>`;
    row.firstChild.textContent = x.label; row.children[1].textContent = x.size; row.lastChild.href = x.url;
    list.appendChild(row);
  });
}

export function footer(app) {
  return app.session.upload.state === 'done' ? 'Export as often as you like — the video stays on the server for 24 h.'
    : 'The upload is still running.';
}
