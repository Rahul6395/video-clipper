// Step 2 – Moments: choose start / end with the player, the number boxes, I / O keys,
// and the zoomable timeline (thumbnails from the server). Auto Clips (✨ Find best moments) is in
// ../moments-ai.js.

import { api } from '../api.js';
import * as autoClips from '../moments-ai.js';
import { Timeline } from '../timeline.js';
import { $, clamp, fmtTime, setVal } from '../ui.js';

let tl = null;
let lastSource = null;

export function init(app) {
  const setRange = (a, b, key) => app.store.set((p) => { p.start = a; p.end = b; }, { key });
  tl = new Timeline($('#timeline'), {
    getDuration: () => app.videoInfo().duration,
    getRange: () => [app.project?.start || 0, app.project?.end || 0],
    setRange,
    getTime: () => app.media.time,
    seek: (t) => app.media.seek(t),
    thumbUrl: null,   // set when the upload is finished (see render)
    getAspect: () => { const i = app.videoInfo(); return i.width / i.height; },
  });

  $('#tlIn').onclick = () => tl.zoom(0.5, app.media.time);
  $('#tlOut').onclick = () => tl.zoom(2, app.media.time);
  $('#tlFit').onclick = () => tl.fit();
  $('#tlSel').onclick = () => tl.zoomToClip();

  $('#nStart').addEventListener('change', (e) => setStart(app, +e.target.value, true));
  $('#nEnd').addEventListener('change', (e) => setEnd(app, +e.target.value, true));
  $('#setStart').onclick = () => setStart(app, app.media.time);
  $('#setEnd').onclick = () => setEnd(app, app.media.time);
  $('#playClip').onclick = () => playClip(app);
  autoClips.init(app, tl);
}

const snap = (t) => Math.round(t * 10) / 10;
// Setting the start AFTER the end (or the end before the start) moves the other one too,
// keeping the clip length, instead of silently refusing.
export function setStart(app, v, seek) {
  const p = app.project; if (!p) return;
  const dur = app.videoInfo().duration, len = p.end - p.start;
  const a = snap(clamp(+v || 0, 0, dur - 0.1));
  const b = a < p.end - 0.05 ? p.end : snap(Math.min(dur, a + len));
  app.store.set((d) => { d.start = a; d.end = Math.max(b, a + 0.1); });
  if (seek) app.media.seek(a);
}
export function setEnd(app, v, seek) {
  const p = app.project; if (!p) return;
  const dur = app.videoInfo().duration, len = p.end - p.start;
  const b = snap(clamp(+v || 0, 0.1, dur));
  const a = b > p.start + 0.05 ? p.start : snap(Math.max(0, b - len));
  app.store.set((d) => { d.end = b; d.start = Math.min(a, b - 0.1); });
  if (seek) app.media.seek(b);
}
function playClip(app) {
  const p = app.project; if (!p) return;
  if (!app.media.paused) { app.media.pause(); return; }
  app.media.seek(p.start);
  app.session.stopAtEnd = true;
  app.media.play();
}

export function render(app) {
  // the one player lives here in this step (moving a <video> pauses it, so only when needed)
  if ($('#stage').parentElement !== $('#stageSlot2')) $('#stageSlot2').appendChild($('#stage'));
  const p = app.project; if (!p) return;
  setVal($('#nStart'), p.start.toFixed(2));
  setVal($('#nEnd'), p.end.toFixed(2));
  const dur = app.videoInfo().duration;
  $('#nStart').max = $('#nEnd').max = dur;
  $('#clipLen').textContent = fmtTime(p.end - p.start);
  $('#fullLen').textContent = fmtTime(dur);
  $('#playClip').firstChild.textContent = app.media.paused ? '▶ Play clip ' : '❚❚ Pause ';
  // thumbnails come from the server, so only after the upload
  const sid = app.session.info ? app.session.sourceId : null;
  if (sid !== lastSource) {
    lastSource = sid;
    tl.o.thumbUrl = sid ? (t) => api.frameUrl(sid, t, 192) : null;
    tl.fit();
  }
  tl.dirty = true;
  autoClips.render();
}

export function frame(app) {
  if (!app.project) return;
  tl.draw();
  $('#tlZoomLabel').textContent = tl.zoomLabel();
  autoClips.frame();
}

export function onKey(e, app) {
  if (autoClips.onKey(e)) return;
  const m = app.media;
  if (e.key === ' ') {
    if (/BUTTON|VIDEO|A/.test(document.activeElement.tagName)) return;   // they handle Space themselves
    e.preventDefault(); playClip(app);
  } else if (e.key === 'i' || e.key === 'I') setStart(app, m.time);
  else if (e.key === 'o' || e.key === 'O') setEnd(app, m.time);
  else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
    if (document.activeElement?.tagName === 'VIDEO') return;
    e.preventDefault();
    const step = (e.shiftKey ? 1 : 0.1) * (e.key === 'ArrowLeft' ? -1 : 1);
    m.pause(); m.seek(snap(m.time + step));
  }
}

export function footer(app) {
  const p = app.project;
  return p ? `Clip ${fmtTime(p.start)} → ${fmtTime(p.end)}  (${fmtTime(p.end - p.start)})` : '';
}
