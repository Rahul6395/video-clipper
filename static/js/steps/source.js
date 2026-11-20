// Step 1 – Source: choose a file, upload it in chunks (resumable), or continue a recent project.
// The user can go on to step 2 while the upload runs: the browser plays the local file.

import { api } from '../api.js';
import { CFG, findRecentFor, forgetProject, loadProject, newProject, recentProjects } from '../project.js';
import { Uploader } from '../upload.js';
import { $, fmtBytes, fmtDuration, toast } from '../ui.js';

let uploader = null;
let recentChecked = null;   // [{rec, status}] after asking the server

export function init(app) {
  const input = $('#fileInput'), drop = $('#drop');
  input.addEventListener('change', () => { const f = input.files[0]; input.value = ''; if (f) chooseFile(app, f); });
  drop.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); input.click(); } });
  ['dragenter', 'dragover'].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add('over'); }));
  ['dragleave', 'drop'].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove('over'); }));
  drop.addEventListener('drop', (e) => { const f = e.dataTransfer.files[0]; if (f) chooseFile(app, f); });
  $('#changeFile').onclick = () => input.click();
  $('#upRetry').onclick = () => startUpload(app);
  $('#maxSize').textContent = fmtBytes(CFG.upload.max_bytes);

  // a video the browser can't play: use server frames once the upload is done
  app.media.on('unsupported', (reason) => {
    const note = $('#codecNote');
    note.classList.remove('hidden');
    note.textContent = `${reason} No problem: the server can still cut it. ` +
      (app.session.info ? 'Showing frames from the server instead.' : 'You will see frames from the server when the upload is finished.');
    if (app.session.info) app.media.useFrames(app.session.sourceId, app.session.info);
    app.render();
  });
  // the local video's length is known -> the project can start (before the upload ends)
  app.media.on('meta', () => ensureProject(app, app.media.duration));

  checkRecent(app);
}

/* ---------------- choose a file ---------------- */
async function chooseFile(app, file) {
  const ext = (file.name.match(/\.[^.]+$/) || [''])[0].toLowerCase();
  if (!CFG.limits.video_ext.includes(ext) && !file.type.startsWith('video/')) {
    return toast(`"${file.name}" is not a video file we can use (${CFG.limits.video_ext.join(', ')}).`, 'err', 6000);
  }
  if (file.size > CFG.upload.max_bytes) {
    return toast(`This file is ${fmtBytes(file.size)}. The limit is ${fmtBytes(CFG.upload.max_bytes)}.`, 'err', 6000);
  }
  uploader?.stop();
  const s = app.session;
  Object.assign(s, { file, sourceId: null, info: null, reached: 1,
                     upload: { state: 'idle', sent: 0, total: file.size, speed: 0, eta: Infinity, error: null } });
  $('#codecNote').classList.add('hidden');
  app.store.replace(null);

  // the same file was used before? continue that project (and its upload) if the server still has it
  const rec = findRecentFor(file);
  if (rec) {
    try {
      const st = await api.sourceStatus(rec.id);
      const saved = loadProject(rec.id);
      s.sourceId = rec.id;
      if (st.status === 'ready') s.info = st.info;
      if (saved?.project) {
        app.store.replace(saved.project);
        s.reached = saved.reached || 2;
        toast('Continuing your earlier project for this video.', 'ok');
      }
    } catch { forgetProject(rec.id); }
  }
  app.media.setLocal(file);
  if (s.info) app.media.setInfo(s.info);
  startUpload(app);
  app.render();
}

function ensureProject(app, duration) {
  if (app.project || !duration || !app.session.file && !app.session.sourceId) return;
  const f = app.session.file;
  app.store.replace(newProject(f ? { filename: f.name, size: f.size, lastModified: f.lastModified } : null, duration));
  app.session.reached = Math.max(app.session.reached, 1);
  app.persist();
  app.render();
}

/* ---------------- upload ---------------- */
function startUpload(app) {
  const s = app.session;
  if (!s.file) return;
  uploader = new Uploader(s.file, { sourceId: s.sourceId });
  s.upload = { ...s.upload, state: 'uploading', error: null, total: s.file.size };
  uploader
    .on('created', (id) => { s.sourceId = id; app.persist(); })
    .on('progress', (p) => { Object.assign(s.upload, p); throttledRender(app); })
    .on('finishing', () => { s.upload.state = 'finishing'; app.render(); })
    .on('done', (info) => {
      s.upload.state = 'done'; s.upload.sent = s.upload.total;
      s.info = info;
      app.media.setInfo(info);
      if (app.media.mode === 'unsupported') {
        app.media.useFrames(s.sourceId, info);
        $('#codecNote').textContent = "This browser can't play this video format, so you see frames from the server. Export works normally.";
      }
      ensureProject(app, info.duration);
      app.persist();
      app.render();
      toast('Upload finished', 'ok', 2500);
      app.onUploaded?.();
    })
    .on('error', (e) => {
      s.upload.state = 'error'; s.upload.error = e.message;
      app.render();
      toast(`Upload stopped: ${e.message}`, 'err', 7000);
    });
  uploader.start();
}

let lastRender = 0;
function throttledRender(app) {
  const now = performance.now();
  if (now - lastRender > 250) { lastRender = now; app.render(); }
}

/* ---------------- recent projects ---------------- */
async function checkRecent(app) {
  const list = recentProjects();
  if (!list.length) return;
  recentChecked = [];
  for (const rec of list) {
    try {
      const st = await api.sourceStatus(rec.id);
      recentChecked.push({ rec, status: st.status, info: st.info });
    } catch (e) {
      if (e.status === 404) forgetProject(rec.id);   // deleted on the server (expired)
    }
  }
  app.render();
}

async function openRecent(app, item) {
  const { rec, status, info } = item;
  if (status !== 'ready') {
    toast(`Choose "${rec.filename}" again to continue its upload.`, 'info', 6000);
    $('#fileInput').click();
    return;
  }
  uploader?.stop();
  const saved = loadProject(rec.id);
  const s = app.session;
  Object.assign(s, { file: null, sourceId: rec.id, info, reached: saved?.reached || 2,
                     upload: { state: 'done', sent: rec.size, total: rec.size, speed: 0, eta: 0, error: null } });
  $('#codecNote').classList.add('hidden');
  app.store.replace(saved?.project || newProject({ filename: rec.filename, size: rec.size, lastModified: rec.lastModified }, info.duration));
  app.media.setRemote(rec.id);   // stream the uploaded file from the server
  app.media.setInfo(info);
  app.goto(Math.min(3, s.reached));
}

/* ---------------- render ---------------- */
export function render(app) {
  const s = app.session, f = s.file;
  const showCard = !!(f || s.sourceId);
  $('#fileCard').classList.toggle('hidden', !showCard);
  $('#drop').classList.toggle('hidden', showCard);
  if (showCard) {
    const name = f?.name || app.project?.source?.filename || 'Video';
    $('#fileName').textContent = name;
    const i = app.videoInfo();
    $('#fileMeta').textContent = [fmtBytes(f?.size || s.upload.total), i.width ? `${i.width}×${i.height}` : '',
      i.duration ? fmtDuration(i.duration) : '', s.info?.fps ? `${s.info.fps} fps` : ''].filter(Boolean).join(' · ');
    const u = s.upload, pct = u.total ? u.sent / u.total * 100 : 0;
    const bar = $('#upBar');
    bar.querySelector('i').style.width = `${pct}%`;
    bar.classList.toggle('ok', u.state === 'done');
    $('#upStats').innerHTML = {
      uploading: `<span>Uploading <b>${pct.toFixed(0)}%</b></span><span>${fmtBytes(u.sent)} of ${fmtBytes(u.total)}</span>` +
                 `<span>${u.speed ? fmtBytes(u.speed) + '/s' : '…'}</span><span>${isFinite(u.eta) ? fmtDuration(u.eta) + ' left' : ''}</span>`,
      finishing: '<span>Checking the video on the server…</span>',
      done: '<span style="color:var(--ok)">✓ Uploaded — you can make many clips from this video</span>',
      error: `<span style="color:var(--err)">Upload stopped: ${escapeHtml(u.error || '')}</span>`,
      idle: '',
    }[u.state];
    $('#upRetry').classList.toggle('hidden', u.state !== 'error');
    const thumb = s.info && s.sourceId ? `url(${api.frameUrl(s.sourceId, Math.min(1, s.info.duration / 2), 240)})` : '';
    $('#fileThumb').style.backgroundImage = thumb;
  }

  // recent projects (not the one that is open now)
  const items = (recentChecked || []).filter((x) => x.rec.id !== s.sourceId);
  $('#recentCard').classList.toggle('hidden', !items.length);
  const box = $('#recentList');
  box.innerHTML = '';
  for (const item of items) {
    const { rec, status } = item;
    const row = document.createElement('div');
    row.className = 'recent-item';
    row.innerHTML = `<div class="thumb"></div><div style="flex:1;min-width:0"><div class="name"></div>
      <div class="muted small"></div></div><button class="btn sm">${status === 'ready' ? 'Open' : 'Continue upload'}</button>`;
    row.querySelector('.name').textContent = rec.filename;
    row.querySelector('.small').textContent = [fmtBytes(rec.size), rec.duration ? fmtDuration(rec.duration) : '',
      status === 'ready' ? 'uploaded' : 'upload not finished', new Date(rec.savedAt).toLocaleString()].filter(Boolean).join(' · ');
    if (status === 'ready') row.querySelector('.thumb').style.backgroundImage = `url(${api.frameUrl(rec.id, 1, 160)})`;
    row.querySelector('button').onclick = () => openRecent(app, item);
    box.appendChild(row);
  }
}

export function footer(app) {
  const s = app.session;
  if (!s.file && !s.sourceId) return 'Choose a video to start';
  if (!app.project) return s.upload.state === 'error' ? 'The upload stopped. Retry it to continue.'
    : 'Reading the video… (for formats this browser cannot play, wait for the upload)';
  return s.upload.state === 'done' ? 'Ready. Next: choose the part you want.'
    : 'You can continue while the upload runs in the background.';
}

function escapeHtml(t) {
  return t.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
