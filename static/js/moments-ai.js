// Auto Clips (Moments step): settings, the analysis job, the hype graph and the moment cards.
//
// Two places hold a moment:
//   server  (moments.json, kept in S.doc) = what was found: title, scores, reason, transcript…
//   project (the store)                   = the user's decisions: p.moments.items[id] = {status, start, end}
// So Accept / Reject / new times go through app.store.set() -> Undo / Redo + autosave, and sync()
// sends every difference to the server with PATCH (also the ones that Undo makes).

import { api } from './api.js';
import { fillCaptions, info as clipInfo } from './clips.js';
import { $, buildSeg, clamp, debounce, fmtTime, setSeg, toast } from './ui.js';

const LANGS = { auto: 'Auto-detect', en: 'English', hi: 'Hindi', es: 'Spanish', fr: 'French', de: 'German', pt: 'Portuguese',
                it: 'Italian', ar: 'Arabic', bn: 'Bengali', ur: 'Urdu', ta: 'Tamil', te: 'Telugu', mr: 'Marathi', ja: 'Japanese',
                ko: 'Korean', zh: 'Chinese', ru: 'Russian', tr: 'Turkish', id: 'Indonesian' };
const STATUS_LABEL = { pending: 'Pending', accepted: '✓ Accepted', rejected: '✕ Rejected' };
const COLORS = { pending: '#ffb800', accepted: '#2ecc71', rejected: '#ff5a5a' };
const snap = (t) => Math.round(t * 10) / 10;
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

let app = null, tl = null;
const S = {
  sid: null, doc: null, loading: false,
  job: null,                 // {id, progress, message} while an analysis runs
  llm: null,                 // /api/moments/llm (provider, paid, estimate, transcribe)
  open: false,               // settings panel
  form: { min: 50, max: 60, count: 10, mode: null, type: 'gaming', lang: 'auto', model: '', range: 'all', ai: true },
  filter: 'all', sort: 'score', active: null,
  synced: new Map(),         // id -> {status, start, end} as the server has it
  inflight: new Set(),
  listSig: '', graphSig: '', miniSig: new Map(),
};

/* ---------------- moments: server info + the user's decisions ---------------- */
const projItems = () => app.project?.moments?.items || {};
function all() {
  if (!S.doc) return [];
  const pi = projItems();
  return S.doc.moments.map((m) => ({ ...m, ...(pi[m.id] || {}) }));
}
const byId = (id) => all().find((m) => m.id === id);
const settings = () => S.doc?.settings || { min_len: S.form.min, max_len: S.form.max };
const lenOk = (L) => L >= settings().min_len - 0.05 && L <= settings().max_len + 0.05;

function visible() {
  let list = all();
  if (S.filter !== 'all') list = list.filter((m) => m.status === S.filter);
  return list.sort(S.sort === 'time' ? (a, b) => a.start - b.start : (a, b) => (b.score ?? -1) - (a.score ?? -1) || a.start - b.start);
}

function setItem(id, fn, opts = {}) {
  app.store.set((p) => {
    p.moments ||= { items: {} };
    const m = S.doc.moments.find((x) => x.id === id);
    const it = p.moments.items[id] ||= { status: m.status, start: m.start, end: m.end };
    fn(it, p);
  }, opts);
}

/* ---------------- talking to the server ---------------- */
async function loadDoc() {
  const sid = S.sid;
  S.loading = true;
  try {
    const doc = await api.moments(sid);
    if (sid !== S.sid) return;
    S.doc = doc.moments.length || doc.settings ? doc : null;
    // titles + hooks for the Clips list, and the cached transcript for their captions
    clipInfo.moments = new Map((doc.moments || []).map((m) => [m.id, { title: m.title, hook: m.hook }]));
    clipInfo.settings = doc.settings || null;
    if (doc.settings?.mode === 'smart' && clipInfo.transcriptFor !== sid) loadTranscript(sid);
    S.synced = new Map((doc.moments || []).map((m) => [m.id, { status: m.status, start: m.start, end: m.end }]));
    if (doc.settings) Object.assign(S.form, { min: doc.settings.min_len, max: doc.settings.max_len, count: doc.settings.count,
      mode: doc.settings.mode, type: doc.settings.content_type, lang: doc.settings.language, model: doc.settings.model || '' });
    // new moments go into the project, and moments a new run replaced leave it
    // (no undo step: nothing was decided yet)
    const pi = projItems(), ids = new Set((doc.moments || []).map((m) => m.id));
    const missing = (doc.moments || []).filter((m) => !pi[m.id]), stale = Object.keys(pi).filter((id) => !ids.has(id));
    if (missing.length || stale.length) {
      app.store.set((p) => {
        p.moments ||= { items: {} };
        for (const m of missing) p.moments.items[m.id] = { status: m.status, start: m.start, end: m.end };
        for (const id of stale) delete p.moments.items[id];
      }, { history: false });
    }
    if (doc.job && !S.job) poll(doc.job);
    sync();
  } catch (e) {
    if (e.status !== 404) toast(`Could not load the moments: ${e.message}`, 'err');
  } finally {
    S.loading = false;
    app.render();
  }
}

async function loadTranscript(sid) {
  clipInfo.transcriptFor = sid;
  try {
    const tr = await api.transcript(sid);
    if (sid !== S.sid) return;
    clipInfo.transcript = tr;
    fillCaptions(app);
  } catch (e) {
    if (sid === S.sid) clipInfo.transcriptFor = null;   // 404 = not made yet: try again after the next analysis
  }
}

const syncSoon = debounce(() => sync(), 200);
function sync() {
  if (!S.doc || !S.sid) return;
  const sid = S.sid;
  for (const [id, v] of Object.entries(projItems())) {
    const srv = S.synced.get(id);
    if (!srv || S.inflight.has(id)) continue;
    if (srv.status === v.status && srv.start === v.start && srv.end === v.end) continue;
    if (!lenOk(v.end - v.start)) continue;          // the card shows a warning; nothing is saved
    S.inflight.add(id);
    api.patchMoment(sid, id, { status: v.status, start: v.start, end: v.end }).then((m) => {
      if (sid !== S.sid) return;
      S.synced.set(id, { status: m.status, start: m.start, end: m.end });
      const i = S.doc.moments.findIndex((x) => x.id === id);
      if (i >= 0) S.doc.moments[i] = m;
      S.listSig = '';
      syncSoon();
    }).catch((e) => {
      toast(e.message, 'err');
      if (e.status === 400) setItem(id, (it) => Object.assign(it, srv), { history: false });   // back to what is saved
    }).finally(() => { S.inflight.delete(id); app.render(); });
  }
}

async function poll(jobId) {
  S.job = { id: jobId, progress: 0, message: 'Starting…' };
  app.render();
  const sid = S.sid;
  for (;;) {
    let j;
    try { j = await api.job(jobId); } catch (e) { toast(`Lost the analysis job: ${e.message}`, 'err'); break; }
    if (sid !== S.sid) return;
    S.job.progress = j.progress; S.job.message = j.message || (j.status === 'queued' ? 'Waiting for a free worker…' : 'Working…');
    app.render();
    if (j.status === 'done') {
      S.job = null;
      await loadDoc();
      const n = j.result?.found ?? 0;
      toast(n ? `${n} moment${n === 1 ? '' : 's'} found` : 'No new moments found', n ? 'ok' : 'warn');
      if (n && !S.active) S.active = visible()[0]?.id || null;
      app.render();
      return;
    }
    if (j.status === 'error') { S.job = null; $('#amErr').textContent = j.error; toast(j.error, 'err', 7000); app.render(); return; }
    await new Promise((r) => setTimeout(r, 700));
  }
  S.job = null; app.render();
}

function settingsBody() {
  const f = S.form, p = app.project;
  const body = { min_len: +f.min, max_len: +f.max, count: +f.count, mode: f.mode, content_type: f.type,
                 language: f.lang, model: f.model || null, use_ai: !!f.ai };
  if (f.range === 'sel' && p) { body.range_start = +p.start.toFixed(2); body.range_end = +p.end.toFixed(2); }
  return body;
}

async function start() {
  $('#amErr').textContent = '';
  const f = S.form;
  if (!(f.min >= 15 && f.max <= 90 && f.min <= f.max)) { $('#amErr').textContent = 'Clip length must be 15–90 s and min ≤ max'; return; }
  try {
    const r = await api.findMoments(S.sid, settingsBody());
    S.open = false;
    poll(r.id);
  } catch (e) { $('#amErr').textContent = e.message; }
}

async function more() {
  try { poll((await api.moreMoments(S.sid)).id); } catch (e) { toast(e.message, 'err'); }
}

async function addHere() {
  const dur = app.videoInfo().duration, st = settings();
  const len = Math.min(dur, (st.min_len + st.max_len) / 2);
  let a = snap(app.media.time), b = snap(a + len);
  if (b > dur) { b = snap(dur); a = snap(Math.max(0, b - len)); }
  try {
    const m = await api.addMoment(S.sid, a, b);
    await loadDoc();
    S.active = m.id; S.filter = S.filter === 'all' || S.filter === 'pending' ? S.filter : 'all';
    app.render();
    scrollToActive();
  } catch (e) { toast(e.message, 'err'); }
}

async function refreshLlm() {
  try { S.llm = await api.momentsLlm(S.form.count, S.form.max); } catch { S.llm = null; }
  if (S.form.mode == null) S.form.mode = S.llm?.transcribe ? 'smart' : 'fast';
  app.render();
}
const refreshLlmSoon = debounce(refreshLlm, 300);

/* ---------------- decisions + playing ---------------- */
function decide(id, status) {
  const m = byId(id); if (!m) return;
  const next = m.status === status ? 'pending' : status;     // pressing it again = back to pending
  setItem(id, (it, p) => {
    it.status = next;
    if (next === 'accepted') (p.clips ||= { active: null, hook: false, items: {} }).open = id;   // = the clip in Adjust
  });
  if (next !== 'pending') step(1, true);
}

function step(dir, fromDecision = false) {
  const list = visible(); if (!list.length) return;
  let i = list.findIndex((m) => m.id === S.active);
  if (i < 0) i = dir > 0 ? -1 : list.length;
  // after Accept / Reject in the "Pending" filter the card leaves the list: stay at the same place
  const j = fromDecision && S.filter === 'pending' ? i : i + dir;
  const n = list[clamp(j, 0, list.length - 1)] || list[list.length - 1];
  if (n) openMoment(n.id, false);
}

function openMoment(id, seek = true) {
  S.active = id;
  const m = byId(id);
  if (m && seek) { app.media.pause(); app.session.stopAt = null; app.media.seek(m.start); }
  app.render();
  scrollToActive();
}

function scrollToActive() {
  requestAnimationFrame(() => $(`.am-card[data-id="${S.active}"]`)?.scrollIntoView({ block: 'nearest' }));
}

function play(id) {
  const m = byId(id); if (!m) return;
  const media = app.media;
  if (S.active === id && !media.paused && app.session.stopAt != null) { media.pause(); app.session.stopAt = null; app.render(); return; }
  S.active = id;
  const t = media.time;
  // continue where it was paused inside the moment, else from the start
  media.seek(t > m.start + 0.05 && t < m.end - 0.2 && app.session.stopAt === null && S.resume === id ? t : m.start);
  app.session.stopAtEnd = false;
  app.session.stopAt = m.end;
  S.resume = id;
  media.play();
  app.render();
}

function nudge(id, which, d) {
  const dur = app.videoInfo().duration;
  setItem(id, (it) => {
    if (which === 'start') it.start = snap(clamp(it.start + d, 0, it.end - 1));
    else it.end = snap(clamp(it.end + d, it.start + 1, dur));
  }, { key: `am:${id}:${which}` });
}

/* ---------------- drawing: the cards ---------------- */
function scoreClass(s) { return s == null ? 'low' : s >= 75 ? '' : s >= 45 ? 'mid' : 'low'; }

function cardHtml(m) {
  const tags = (m.hashtags || []).join(' ');
  return `<div class="am-card" data-id="${m.id}" tabindex="-1">
    <div class="am-thumb"><img alt="" loading="lazy" src="${api.frameUrl(S.sid, m.peak_t ?? m.start, 320)}"><span class="am-len"></span></div>
    <div class="am-body">
      <div class="am-top"><span class="am-score"></span><b class="am-title">${esc(m.title)}</b><span class="am-badge"></span>
        <span class="spacer"></span><span class="muted small">${m.ai === 'ok' ? 'AI + signals' : m.source === 'manual' ? 'Manual' : 'Signals'}</span></div>
      <div class="muted small am-range"></div>
      <div class="am-reason">${esc(m.reason)}</div>
      ${m.hook ? `<div class="am-hook">Hook: “${esc(m.hook)}”</div>` : ''}
      ${tags ? `<div class="am-tags">${esc(tags)}</div>` : ''}
      <canvas class="am-mini" aria-label="Drag the edges to change the start and end"></canvas>
      <div class="am-actions">
        <button class="btn sm am-play" data-act="play">▶ Play</button>
        <span class="muted small">Start</span><button class="btn sm icon" data-act="s-">−1s</button><button class="btn sm icon" data-act="s+">+1s</button>
        <span class="muted small">End</span><button class="btn sm icon" data-act="e-">−1s</button><button class="btn sm icon" data-act="e+">+1s</button>
        <span class="am-warn"></span><span class="spacer"></span>
        <button class="btn sm am-acc" data-act="accept" title="Accept (A)">✓ Accept</button>
        <button class="btn sm am-rej" data-act="reject" title="Reject (R)">✕ Reject</button>
      </div>
      ${m.text ? `<details class="am-text"><summary>Show transcript</summary><p>${esc(m.text)}</p></details>` : ''}
    </div></div>`;
}

function updateCard(el, m) {
  el.classList.toggle('active', m.id === S.active);
  el.classList.toggle('accepted', m.status === 'accepted');
  el.classList.toggle('rejected', m.status === 'rejected');
  const sc = el.querySelector('.am-score');
  sc.textContent = m.score == null ? '—' : `🔥 ${m.score}`;
  sc.className = `am-score ${scoreClass(m.score)}`;
  sc.title = m.score == null ? 'No score (manual)' : `signal ${m.signal_score ?? '—'}${m.ai_score != null ? ` · AI ${m.ai_score}` : ''}`;
  const b = el.querySelector('.am-badge');
  b.textContent = STATUS_LABEL[m.status]; b.className = `am-badge ${m.status}`;
  const L = m.end - m.start;
  el.querySelector('.am-len').textContent = fmtTime(L);
  el.querySelector('.am-range').textContent = `${fmtTime(m.start)} → ${fmtTime(m.end)} · ${L.toFixed(1)} s`;
  const st = settings();
  el.querySelector('.am-warn').textContent = lenOk(L) ? '' : `⚠ ${L.toFixed(1)} s is outside ${st.min_len}–${st.max_len} s (not saved)`;
  const playing = m.id === S.active && !app.media.paused && app.session.stopAt != null;
  el.querySelector('.am-play').textContent = playing ? '❚❚ Pause' : '▶ Play';
  const acc = el.querySelector('.am-acc'), rej = el.querySelector('.am-rej');
  acc.classList.toggle('ok', m.status === 'accepted');
  acc.textContent = m.status === 'accepted' ? '✓ Accepted' : '✓ Accept';
  rej.classList.toggle('primary', m.status === 'rejected');
  rej.textContent = m.status === 'rejected' ? '✕ Rejected' : '✕ Reject';
}

function renderCards() {
  const box = $('#amCards'), list = visible();
  const sig = `${S.sid}|${S.filter}|${S.sort}|` + list.map((m) => `${m.id}:${m.title}:${m.text?.length}`).join(',');
  if (sig !== S.listSig) {
    S.listSig = sig;
    box.innerHTML = list.length ? list.map(cardHtml).join('')
      : S.doc ? `<div class="muted small">No ${S.filter === 'all' ? '' : S.filter + ' '}moments.</div>` : '';
    S.miniSig.clear();
  }
  const map = new Map(list.map((m) => [m.id, m]));
  for (const el of box.querySelectorAll('.am-card')) { const m = map.get(el.dataset.id); if (m) updateCard(el, m); }
}

/* ---------------- drawing: mini timeline on each card ---------------- */
function miniView(m) {
  const dur = app.videoInfo().duration;
  const a = Math.min(m.orig_start ?? m.start, m.start), b = Math.max(m.orig_end ?? m.end, m.end);
  return [Math.max(0, a - 15), Math.min(dur, b + 15)];
}

function drawMini(cv, m, view) {
  const dpr = window.devicePixelRatio || 1, W = cv.clientWidth, H = cv.clientHeight;
  if (!W) return;
  if (cv.width !== Math.round(W * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
  const g = cv.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
  const [v0, v1] = view, x = (t) => (t - v0) / (v1 - v0) * W;
  // the hype curve inside this view
  const c = S.doc?.curve;
  if (c) {
    g.fillStyle = '#ff3d6e33'; g.beginPath(); g.moveTo(0, H);
    for (let px = 0; px <= W; px += 2) {
      const t = v0 + px / W * (v1 - v0), v = c.values[Math.min(c.values.length - 1, Math.floor(t / c.step))] || 0;
      g.lineTo(px, H - v / 100 * (H - 4));
    }
    g.lineTo(W, H); g.fill();
  }
  const xa = x(m.start), xb = x(m.end), ok = lenOk(m.end - m.start);
  g.fillStyle = ok ? '#ffffff22' : '#ffb80033'; g.fillRect(xa, 0, xb - xa, H);
  g.strokeStyle = ok ? COLORS[m.status] : '#ffb800'; g.lineWidth = 2; g.strokeRect(xa + 1, 1, xb - xa - 2, H - 2);
  for (const xh of [xa, xb]) { g.fillStyle = ok ? COLORS[m.status] : '#ffb800'; g.fillRect(xh - 3, 0, 6, H); }
  if (m.peak_t != null) { g.fillStyle = '#fff'; g.beginPath(); g.arc(x(m.peak_t), 6, 3, 0, 7); g.fill(); }
  const t = app.media.time;
  if (m.id === S.active && t >= v0 && t <= v1) { g.fillStyle = '#fff'; g.fillRect(x(t) - 1, 0, 2, H); }
}

function bindMini(box) {
  box.addEventListener('pointerdown', (e) => {
    const cv = e.target.closest('.am-mini'); if (!cv || e.button !== 0) return;
    const id = cv.closest('.am-card').dataset.id, m = byId(id); if (!m) return;
    e.preventDefault(); e.stopPropagation();
    const view = miniView(m), rect = cv.getBoundingClientRect();
    const toT = (cx) => view[0] + (cx - rect.left) / rect.width * (view[1] - view[0]);
    const xa = (m.start - view[0]) / (view[1] - view[0]) * rect.width + rect.left;
    const xb = (m.end - view[0]) / (view[1] - view[0]) * rect.width + rect.left;
    const mode = Math.abs(e.clientX - xa) <= 8 ? 'start' : Math.abs(e.clientX - xb) <= 8 ? 'end' : null;
    S.active = id;
    cv._view = view;                 // keep the view still while dragging
    if (!mode) { app.media.pause(); app.session.stopAt = null; app.media.seek(snap(toT(e.clientX))); app.render(); return; }
    const key = `am:${id}:${mode}:${Date.now()}`, dur = app.videoInfo().duration;
    cv.setPointerCapture(e.pointerId);
    const move = (ev) => {
      const t = snap(clamp(toT(ev.clientX), 0, dur));
      setItem(id, (it) => { if (mode === 'start') it.start = Math.min(t, it.end - 1); else it.end = Math.max(t, it.start + 1); }, { key });
      app.media.seek(mode === 'start' ? byId(id).start : byId(id).end);
    };
    const up = () => { cv.removeEventListener('pointermove', move); cv.removeEventListener('pointerup', up); cv._view = null; app.render(); };
    cv.addEventListener('pointermove', move); cv.addEventListener('pointerup', up);
  });
}

/* ---------------- drawing: the hype graph under the big timeline ---------------- */
function graphBlocks() {
  const W = $('#hypeGraph').clientWidth, { start: v0, end: v1 } = tl.view;
  return all().map((m) => ({ m, x0: (m.start - v0) / (v1 - v0) * W, x1: (m.end - v0) / (v1 - v0) * W }));
}

function drawGraph() {
  const cv = $('#hypeGraph'), c = S.doc?.curve;
  if (!c) return;
  const { start: v0, end: v1 } = tl.view, t = app.media.time;
  const sig = `${v0}|${v1}|${t.toFixed(2)}|${S.active}|${JSON.stringify(projItems())}|${S.doc.updated}|${cv.clientWidth}`;
  if (sig === S.graphSig) return;
  S.graphSig = sig;
  const dpr = window.devicePixelRatio || 1, W = cv.clientWidth, H = cv.clientHeight;
  if (!W) return;
  if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
  const g = cv.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
  // moments as coloured blocks
  for (const { m, x0, x1 } of graphBlocks()) {
    if (x1 < 0 || x0 > W) continue;
    g.fillStyle = COLORS[m.status] + (m.status === 'rejected' ? '22' : '33');
    g.fillRect(x0, 0, Math.max(2, x1 - x0), H);
    g.fillStyle = COLORS[m.status]; g.fillRect(x0, H - 5, Math.max(2, x1 - x0), 5);
    if (m.id === S.active) { g.strokeStyle = '#fff'; g.lineWidth = 2; g.strokeRect(x0 + 1, 1, Math.max(2, x1 - x0) - 2, H - 2); }
  }
  // the score over time
  g.beginPath(); g.moveTo(0, H);
  for (let px = 0; px <= W; px += 1) {
    const tt = v0 + px / W * (v1 - v0), v = c.values[Math.min(c.values.length - 1, Math.max(0, Math.floor(tt / c.step)))] || 0;
    g.lineTo(px, H - 6 - v / 100 * (H - 10));
  }
  g.lineTo(W, H);
  const grad = g.createLinearGradient(0, 0, 0, H); grad.addColorStop(0, '#ff3d6ecc'); grad.addColorStop(1, '#ff3d6e22');
  g.fillStyle = grad; g.fill();
  const xp = (t - v0) / (v1 - v0) * W;
  if (xp >= 0 && xp <= W) { g.fillStyle = '#fff'; g.fillRect(Math.round(xp) - 1, 0, 2, H); }
  g.fillStyle = '#9aa3b2'; g.font = '11px system-ui'; g.textBaseline = 'top'; g.fillText('Hype', 6, 4);
}

/* ---------------- settings panel ---------------- */
function renderSettings() {
  const f = S.form, L = S.llm, panel = $('#amSettings');
  panel.classList.toggle('hidden', !S.open);
  if (!S.open) return;
  panel.classList.toggle('fast', f.mode !== 'smart');
  for (const [el, v] of [[$('#amMin'), f.min], [$('#amMax'), f.max]]) if (el !== document.activeElement) el.value = v;
  setSeg($('#amCount'), String(f.count)); setSeg($('#amMode'), f.mode || 'fast'); setSeg($('#amRange'), f.range);
  $('#amType').value = f.type; $('#amLang').value = f.lang; $('#amModel').value = f.model;
  const p = app.project;
  $('#amRange').querySelectorAll('label')[1].lastChild.textContent = p ? `Selected part (${fmtTime(p.start)}–${fmtTime(p.end)})` : 'Selected part';
  const smartOk = !!L?.transcribe;
  $('#amMode').querySelectorAll('label')[1].classList.toggle('disabled', !smartOk);
  $('#amModeHint').textContent = f.mode === 'smart'
    ? 'Smart: sound + picture + the transcript (the whole video is transcribed once and cached; it is reused for captions) + AI ranking.'
    : `Fast: sound + picture only, no transcript.${smartOk ? '' : ' (Smart needs faster-whisper on the server.)'}`;
  const ai = $('#amAi');
  ai.disabled = !L?.enabled; ai.checked = !!(f.ai && L?.enabled);
  $('#amAiLabel').textContent = L?.enabled ? `Use the AI (${L.provider}${L.model ? ' · ' + L.model : ''})`
    : L?.error ? `AI off: ${L.error}` : 'No AI provider set (LLM_PROVIDER in .env) – signal score only';
  const cost = $('#amCost'), showCost = f.mode === 'smart' && f.ai && L?.enabled && L.paid;
  cost.classList.toggle('hidden', !showCost);
  if (showCost) {
    const e = L.estimate;
    cost.textContent = `AI ranking sends only the transcript text of ~${e.candidates} candidates to ${L.provider} (${L.model}) in ${e.requests} request${e.requests === 1 ? '' : 's'}: `
      + `about ${e.input_tokens.toLocaleString()} input + ${e.output_tokens.toLocaleString()} output tokens`
      + (e.cost_usd != null ? ` ≈ $${e.cost_usd.toFixed(3)} per run.` : ' (price unknown – add the model to app/moments/llm/prices.json).')
      + ' The API key stays on the server.';
  }
  $('#amRun').textContent = showCost ? 'Start (uses the paid AI)' : 'Start';
}

/* ---------------- public: called by steps/moments.js ---------------- */
export function init(a, timeline) {
  app = a; tl = timeline;
  $('#amLang').innerHTML = Object.entries(LANGS).map(([k, v]) => `<option value="${k}">${v}</option>`).join('');
  buildSeg($('#amCount'), 'amCount', { 5: '5', 10: '10', 20: '20' }, (v) => { S.form.count = +v; refreshLlmSoon(); });
  buildSeg($('#amMode'), 'amMode', { fast: 'Fast', smart: 'Smart' }, (v) => { S.form.mode = v; app.render(); });
  buildSeg($('#amRange'), 'amRange', { all: 'Whole video', sel: 'Selected part' }, (v) => { S.form.range = v; app.render(); });
  buildSeg($('#amFilter'), 'amFilter', { all: 'All', pending: 'Pending', accepted: 'Accepted', rejected: 'Rejected' },
    (v) => { S.filter = v; app.render(); });
  $('#amMin').addEventListener('change', (e) => { S.form.min = clamp(+e.target.value || 50, 15, 90); app.render(); });
  $('#amMax').addEventListener('change', (e) => { S.form.max = clamp(+e.target.value || 60, 15, 90); refreshLlmSoon(); app.render(); });
  $('#amType').onchange = (e) => { S.form.type = e.target.value; };
  $('#amLang').onchange = (e) => { S.form.lang = e.target.value; };
  $('#amModel').onchange = (e) => { S.form.model = e.target.value; };
  $('#amAi').onchange = (e) => { S.form.ai = e.target.checked; app.render(); };
  $('#amSort').onchange = (e) => { S.sort = e.target.value; app.render(); };
  $('#amFind').onclick = () => { S.open = !S.open; if (S.open) refreshLlm(); app.render(); };
  $('#amClose').onclick = () => { S.open = false; app.render(); };
  $('#amRun').onclick = start;
  $('#amMore').onclick = more;
  $('#amAdd').onclick = addHere;

  const box = $('#amCards');
  bindMini(box);
  box.addEventListener('click', (e) => {
    const card = e.target.closest('.am-card'); if (!card) return;
    const id = card.dataset.id, act = e.target.closest('[data-act]')?.dataset.act;
    if (e.target.closest('summary, .am-mini')) { S.active = id; app.render(); return; }
    if (!act) { if (S.active !== id) openMoment(id); return; }
    S.active = id;
    if (act === 'play') play(id);
    else if (act === 'accept') decide(id, 'accepted');
    else if (act === 'reject') decide(id, 'rejected');
    else nudge(id, act[0] === 's' ? 'start' : 'end', act[1] === '+' ? 1 : -1);
    app.render();
  });

  const graph = $('#hypeGraph');
  graph.addEventListener('click', (e) => {
    const x = e.clientX - graph.getBoundingClientRect().left;
    const hit = graphBlocks().filter((b) => x >= b.x0 - 2 && x <= b.x1 + 2).sort((a, b) => (a.x1 - a.x0) - (b.x1 - b.x0))[0];
    if (hit) { if (S.filter !== 'all' && hit.m.status !== S.filter) S.filter = 'all'; openMoment(hit.m.id); return; }
    const { start: v0, end: v1 } = tl.view;
    app.media.seek(snap(v0 + x / graph.clientWidth * (v1 - v0)));
  });

  app.store.subscribe(() => syncSoon());
}

/** Load the moments of the current video (also called by Adjust / Export: their Clips list needs them). */
export function follow() {
  const sid = app.session.info ? app.session.sourceId : null;
  if (sid !== S.sid) {
    Object.assign(S, { sid, doc: null, job: null, active: null, listSig: '', graphSig: '' });
    S.synced.clear();
    Object.assign(clipInfo, { moments: new Map(), settings: null, transcript: null, transcriptFor: null });
    if (sid) { loadDoc(); refreshLlm(); }
  }
  return sid;
}

export function render() {
  const sid = follow();
  $('#autoCard').classList.toggle('hidden', !sid);
  if (!sid) return;
  $('#amFind').disabled = !!S.job;
  renderSettings();
  $('#amProgress').classList.toggle('hidden', !S.job);
  if (S.job) { $('#amBar').style.width = `${S.job.progress}%`; $('#amStage').textContent = `${S.job.message} (${Math.round(S.job.progress)}%)`; }
  const note = S.doc?.note;
  $('#amNote').classList.toggle('hidden', !note);
  $('#amNote').textContent = note ? `ℹ ${note}` : '';
  const has = !!S.doc?.moments?.length;
  $('#amToolbar').classList.toggle('hidden', !S.doc);
  $('#amKeys').classList.toggle('hidden', !has);
  $('#hypeGraph').classList.toggle('hidden', !S.doc?.curve);
  $('#amMore').disabled = !!S.job || !S.doc?.settings;
  const list = all(), count = (s) => list.filter((m) => m.status === s).length;
  const labels = $('#amFilter').querySelectorAll('label');
  [`All ${list.length}`, `Pending ${count('pending')}`, `Accepted ${count('accepted')}`, `Rejected ${count('rejected')}`]
    .forEach((t, i) => { labels[i].lastChild.textContent = t; });
  setSeg($('#amFilter'), S.filter);
  $('#amSort').value = S.sort;
  $('#amSummary').textContent = has ? ` · ${list.length} moments, ${count('accepted')} accepted` : '';
  renderCards();
  S.graphSig = '';
}

export function frame() {
  if (!S.doc) return;
  drawGraph();
  for (const cv of document.querySelectorAll('#amCards .am-mini')) {
    const id = cv.closest('.am-card').dataset.id, m = byId(id); if (!m) continue;
    const view = cv._view || miniView(m);
    const sig = `${m.start}|${m.end}|${m.status}|${view}|${cv.clientWidth}|${m.id === S.active ? app.media.time.toFixed(2) : ''}`;
    if (S.miniSig.get(id) === sig) continue;
    S.miniSig.set(id, sig);
    drawMini(cv, m, view);
  }
}

/** Keys for fast review. Returns true when the key was used. */
export function onKey(e) {
  if (!S.doc?.moments?.length) return false;
  const k = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  if (k === 'j') { step(-1); return true; }
  if (k === 'k') { step(1); return true; }
  if (k === 'u') { if (app.store.undo()) toast('Undo', 'info', 900); return true; }
  if (k === 'Escape' && S.active) { S.active = null; app.render(); return true; }
  if (!S.active || !byId(S.active)) return false;
  if (k === ' ') {
    if (/BUTTON|VIDEO|A|SUMMARY/.test(document.activeElement?.tagName)) return false;
    e.preventDefault(); play(S.active); return true;
  }
  if (k === 'a') { decide(S.active, 'accepted'); return true; }
  if (k === 'r') { decide(S.active, 'rejected'); return true; }
  return false;
}
