// App start-up and the wizard: 1 Source -> 2 Moments -> 3 Adjust -> 4 Publish -> 5 Export.
//
// Two kinds of state:
//   store   = the project (undo/redo, autosave): times, framing, layers…
//   session = things that must NOT be undone: upload progress, video info, current step, selection.

import { api } from './api.js';
import { Media } from './media.js';
import { frameSrcBar, initSrcBar } from './srcbar.js';
import { info as clipInfo, normalize as normalizeClips } from './clips.js';
import { CFG, saveProject, setConfig } from './project.js';
import { createStore } from './store.js';
import { loadLayouts } from './layouts.js';
import { loadFonts } from './text.js';
import { $, $$, debounce, isTyping, toast } from './ui.js';
import * as stepSource from './steps/source.js';
import * as stepMoments from './steps/moments.js';
import * as stepAdjust from './steps/adjust.js';
import * as stepPublish from './steps/publish.js';
import * as stepExport from './steps/export.js';

const STEPS = { 1: stepSource, 2: stepMoments, 3: stepAdjust, 4: stepPublish, 5: stepExport };
const LAST = 5;

export const app = {
  store: createStore(null, { normalize: normalizeClips }),   // clips.js keeps the clips in step
  session: {
    selected: null,      // selected layer id (Layers tab)
    selText: null,       // selected text id (Text tab)
    selRegion: null,     // selected layout slot (its region box on the source)
    facecam: null,       // facecam detection: {state: running|found|none|error, box, confidence, answered}
    step: 1,
    reached: 1,          // highest step the user has opened (steps unlock in order)
    file: null,          // the local File (if any)
    sourceId: null,      // id on the server
    info: null,          // server video info {width, height, duration, fps, has_audio}
    upload: { state: 'idle', sent: 0, total: 0, speed: 0, eta: Infinity, error: null },
    stopAtEnd: false,    // "Play clip" / preview play stop at the clip end
    stopAt: null,        // stop the player at this time (playing one suggested moment)
  },
  media: null,
  get project() { return this.store.get(); },

  /** Video size + length we trust right now (server info wins, else what the browser read). */
  videoInfo() {
    const m = this.media, i = this.session.info;
    return { width: i?.width || m.width, height: i?.height || m.height, duration: i?.duration || m.duration };
  },

  /** Steps unlock in order: every earlier step must be ready, and you can go at most one step further. */
  canEnter(step) {
    if (step === 1) return true;
    if (!this.project) return false;
    for (let i = 1; i < step; i++) if (!this.stepReady(i)) return false;
    return step <= this.session.reached + 1;
  },
  /** Can the user leave this step forward? */
  stepReady(step) {
    const p = this.project;
    if (step <= 0) return true;
    if (step === 1) return !!p;
    if (step === 2) return !!p && p.end - p.start >= 0.1;
    return !!p;
  },
  goto(step) {
    if (step === this.session.step) return;
    if (step > this.session.step && !this.canEnter(step)) return;
    this.media?.pause();
    this.session.stopAtEnd = false;
    this.session.stopAt = null;
    this.session.step = step;
    this.session.reached = Math.max(this.session.reached, step);
    this.persist();
    this.render();
    window.scrollTo({ top: 0 });
  },

  render() {
    if (this.project) clipInfo.video = this.videoInfo();   // clips.js places the hook text with it
    renderChrome();
    STEPS[this.session.step].render?.(this);
  },
  persist: () => {},
};

/* ---------------- header + footer ---------------- */
function renderChrome() {
  const s = app.session;
  for (const sec of $$('.view')) sec.classList.toggle('hidden', +sec.dataset.view !== s.step);
  for (const b of $$('.step-btn')) {
    const n = +b.dataset.step;
    b.classList.toggle('active', n === s.step);
    b.classList.toggle('done', n < s.reached && n !== s.step);
    b.disabled = n !== s.step && !app.canEnter(n);
    b.setAttribute('aria-current', n === s.step ? 'step' : 'false');
  }
  $('#undoBtn').disabled = !app.store.canUndo();
  $('#redoBtn').disabled = !app.store.canRedo();

  // upload pill (visible on every step)
  const u = s.upload, pill = $('#uploadPill');
  pill.classList.toggle('hidden', u.state === 'idle');
  pill.className = 'pill' + (u.state === 'idle' ? ' hidden' : '') + (u.state === 'done' ? ' ok' : '') + (u.state === 'error' ? ' err' : '');
  const pct = u.total ? Math.floor(u.sent / u.total * 100) : 0;
  pill.innerHTML = u.state === 'uploading' ? `Uploading ${pct}% <span class="mini-bar"><i style="width:${pct}%"></i></span>`
    : u.state === 'finishing' ? 'Checking video…'
    : u.state === 'done' ? '✓ Uploaded' : u.state === 'error' ? '⚠ Upload stopped' : '';

  // footer
  $('#backBtn').disabled = s.step === 1;
  $('#nextBtn').classList.toggle('hidden', s.step === LAST);
  $('#nextBtn').disabled = !app.stepReady(s.step);
  $('#nextBtn').textContent = { 1: 'Choose moments →', 2: 'Adjust →', 3: 'Publish →', 4: 'Export →' }[s.step] || 'Next →';
  $('#footMsg').textContent = STEPS[s.step].footer?.(app) || '';
}

/* ---------------- keyboard ---------------- */
function onKey(e) {
  const mod = e.ctrlKey || e.metaKey;
  if (mod && (e.key === 'z' || e.key === 'Z' || e.key === 'y')) {
    if (isTyping()) return;               // the text box has its own undo
    e.preventDefault();
    const redo = e.key === 'y' || e.shiftKey;
    if (redo ? app.store.redo() : app.store.undo()) toast(redo ? 'Redo' : 'Undo', 'info', 900);
    return;
  }
  if (mod || e.altKey || isTyping()) return;
  STEPS[app.session.step].onKey?.(e, app);
}

/* ---------------- start ---------------- */
async function boot() {
  try {
    setConfig(await api.config());
    await loadLayouts();
  } catch (e) {
    document.body.innerHTML = `<p style="padding:40px">Could not reach the server: ${e.message}</p>`;
    return;
  }
  // text fonts load in the background; re-measure the texts when each one arrives
  loadFonts(() => app.render()).catch(() => toast('Could not load the text fonts', 'err'));
  app.media = new Media({ video: $('#srcVideo'), img: $('#srcFrames'), badge: $('#stageBadge'), empty: $('#stageEmpty') });
  initSrcBar(app.media);

  // autosave: the project + which step was reached, keyed by the server source id
  app.persist = debounce(() => {
    if (app.session.sourceId && app.project) {
      saveProject(app.session.sourceId, app.project, { reached: app.session.reached, duration: app.videoInfo().duration });
    }
  }, 400);
  app.store.subscribe(() => { app.persist(); app.render(); });

  for (const b of $$('.step-btn')) b.addEventListener('click', () => app.goto(+b.dataset.step));
  $('#backBtn').onclick = () => app.goto(app.session.step - 1);
  $('#nextBtn').onclick = () => app.goto(app.session.step + 1);
  $('#undoBtn').onclick = () => app.store.undo();
  $('#redoBtn').onclick = () => app.store.redo();
  document.addEventListener('keydown', onKey);
  window.addEventListener('beforeunload', (e) => {
    if (app.session.upload.state === 'uploading') { e.preventDefault(); e.returnValue = ''; }   // don't lose a running upload
  });

  for (const s of Object.values(STEPS)) s.init?.(app);
  app.media.on('meta', () => app.render()).on('play', () => app.render()).on('pause', () => app.render());

  // one animation loop for everything that follows the video (timeline, preview, boxes)
  const loop = () => {
    const s = app.session, p = app.project;
    if (p && s.stopAtEnd && !app.media.paused && app.media.time >= p.end) {
      app.media.pause(); app.media.seek(p.end); s.stopAtEnd = false;
    }
    // "▶ Play" on a suggested moment stops at that moment's end
    if (s.stopAt != null && !app.media.paused && app.media.time >= s.stopAt) {
      app.media.pause(); app.media.seek(s.stopAt); s.stopAt = null; app.render();
    }
    STEPS[s.step].frame?.(app);
    frameSrcBar(app.media);
    requestAnimationFrame(loop);
  };
  requestAnimationFrame(loop);
  app.render();
}

boot();
