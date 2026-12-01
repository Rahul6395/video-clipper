// Step 4 – Publish: a Publish Kit for every accepted clip.
// Left: the clips (with kit status), "Generate for all accepted clips" (with the token / cost
// estimate first), the channel profile and this video's credit (streamer + link).
// Right: the open clip's kit – hooks, titles, thumbnail texts (pick a chip or type), description,
// hashtags per platform, YouTube tags – each with a live counter, 🔒, ↻ Regenerate and 📋 Copy;
// below, the final text per platform (YouTube / Instagram / TikTok / Facebook) exactly as it
// should be pasted. The server builds that text (the same function writes the .txt files).

import { api } from '../api.js';
import { clipIds, clipTitle, info, setVideoHook, switchTo } from '../clips.js';
import { follow as followMoments } from '../moments-ai.js';
import * as kits from '../publish-kit.js';
import * as thumbCard from './thumb.js';
import { $, debounce, fmtTime, toast } from '../ui.js';

const { K, chars } = kits;
const PLATS = { youtube: 'YouTube', instagram: 'Instagram', tiktok: 'TikTok', facebook: 'Facebook' };
const FIELDS = [
  { f: 'hook', label: 'Hook (big text in the video)', opts: true },
  { f: 'title', label: 'Title', opts: true },
  { f: 'thumbnail_text', label: 'Thumbnail text', opts: true },
  { f: 'description', label: 'Description', area: true },
  { f: 'hashtags', label: 'Hashtags' },
  { f: 'tags', label: 'YouTube tags (comma between tags)' },
];
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

let app = null;
let plat = 'youtube', builtFor = '', listSig = '', platSig = '';
let profile = null, credit = { sid: null, streamer: '', source_link: '' };
let batch = null;          // {progress, message} while "Generate for all" runs
let estimate = null, estFor = '';

export function init(a) {
  app = a;
  kits.onChange(() => { if (app.session.step === 4) render(); });
  $('#pkClips').addEventListener('click', (e) => {
    const row = e.target.closest('[data-clip]');
    if (row) { switchTo(app, row.dataset.clip); builtFor = ''; }
  });
  $('#pkGen').onclick = () => { const c = cid(); if (c) kits.generate(app, c, K.kits.has(c)); };
  $('#pkAllBtn').onclick = generateAll;
  $('#pkPlatTabs').addEventListener('click', (e) => {
    const b = e.target.closest('[data-plat]');
    if (b) { plat = b.dataset.plat; platSig = ''; render(); }
  });
  $('#pkPlat').addEventListener('click', (e) => {
    const b = e.target.closest('[data-copy]');
    const kit = K.kits.get(cid());
    if (!b || !kit) return;
    const P = kit.platforms[plat];
    const text = b.dataset.copy === 'all' ? P.text : P[b.dataset.copy] ?? '';
    kits.copy(Array.isArray(text) ? text.join(', ') : text, b.dataset.label || 'Text');
  });
  // credit for this video
  const saveCredit = debounce(async () => {
    const sid = app.session.sourceId; if (!sid) return;
    try {
      const r = await api.patchSource(sid, { streamer: $('#pkStreamer').value, source_link: $('#pkLink').value });
      Object.assign(credit, { streamer: r.streamer, source_link: r.source_link });
      $('#pkCreditErr').textContent = '';
      renderCredit();
    } catch (e) { $('#pkCreditErr').textContent = e.message; }
  }, 600);
  $('#pkStreamer').addEventListener('input', saveCredit);
  $('#pkLink').addEventListener('input', saveCredit);
  initProfile();
  thumbCard.init(app);
}

const cid = () => {
  const p = app.project, id = p?.clips?.active;
  return id && clipIds(p).includes(id) ? id : null;
};

/* ---------------- generate for all ---------------- */
async function generateAll() {
  const p = app.project, ids = clipIds(p), sid = app.session.sourceId;
  if (!ids.length || batch) return;
  const missing = ids.filter((id) => !K.kits.has(id));
  const todo = missing.length ? missing : ids;
  const regenerate = !missing.length;     // all have one: "Regenerate all" for every clip (locked fields stay)
  batch = { progress: 0, message: 'Starting…' };
  render();
  try {
    const clips = Object.fromEntries(todo.map((id) => [id, kits.clipBody(app, id)]));
    const { id } = await api.kitBatch(sid, { clip_ids: todo, regenerate, clips });
    for (;;) {
      const j = await api.job(id);
      batch = { progress: j.progress, message: j.message || 'Working…' };
      render();
      if (j.status === 'done') {
        await Promise.all(todo.map((c) => kits.load(c, true)));
        const f = j.result.failed.length;
        toast(f ? `${j.result.done.length} kits made, ${f} failed: ${j.result.failed[0].error}` : `${j.result.done.length} publish kits ready`, f ? 'warn' : 'ok', 6000);
        break;
      }
      if (j.status === 'error') throw new Error(j.error);
      await new Promise((r) => setTimeout(r, 600));
    }
  } catch (e) { toast(e.message, 'err', 6000); }
  batch = null;
  render();
}

async function refreshEstimate(ids) {
  const p = app.project, n = ids.length;
  const secs = n ? ids.reduce((s, id) => s + p.moments.items[id].end - p.moments.items[id].start, 0) / n : 60;
  const key = `${n}|${Math.round(secs)}`;
  if (key === estFor || !n) return;
  estFor = key;
  try { estimate = await api.kitEstimate(n, secs); } catch { estimate = null; }
  render();
}

function estimateText() {
  const e = estimate;
  if (!e) return '';
  if (!e.enabled) return 'No AI is set up (.env): basic suggestions from the transcript, free.';
  const tok = `≈ ${(e.input_tokens / 1000).toFixed(1)}k input + ${(e.output_tokens / 1000).toFixed(1)}k output tokens`;
  if (!e.paid) return `${e.provider} ${e.model}: ${tok} (free / local)`;
  return `${e.provider} ${e.model}: ${tok} · ${e.cost_usd == null ? 'price unknown' : `≈ $${e.cost_usd.toFixed(3)}`} for ${e.clips} clip${e.clips === 1 ? '' : 's'}`;
}

/* ---------------- the kit editor ---------------- */
function counter(f, kit, value, plat_) {
  const L = kit.limits;
  if (f === 'hook' || f === 'thumbnail_text') {
    const n = chars(value), w = value.trim() ? value.trim().split(/\s+/).length : 0;
    return { text: `${n}/${L[f].chars} · ${w}/${L[f].words} words`, bad: n > L[f].chars || w > L[f].words };
  }
  if (f === 'title') {
    const n = chars(value);
    return { text: `${n}/${L.title.chars} (first ${L.title.visible} show on Shorts)`, bad: n > L.title.chars, warn: n > L.title.visible };
  }
  if (f === 'description') {
    const n = chars(value);
    return { text: `${n}/${L.description.chars} (min ${L.description.min})`, bad: n > L.description.chars, warn: n < L.description.min };
  }
  if (f === 'tags') {
    const tags = splitTags(value);
    const total = tags.reduce((s, t) => s + chars(t) + (t.includes(' ') ? 2 : 0), 0) + Math.max(0, tags.length - 1);
    return { text: `${total}/${L.tags.total} · ${tags.length}/${L.tags.count} tags`, bad: total > L.tags.total || tags.length > L.tags.count };
  }
  if (f === 'hashtags') {
    const n = splitTags(value, true).length, max = L.hashtags[plat_];
    return { text: `${n}/${max}`, bad: n > max };
  }
  return { text: '' };
}
const splitTags = (v, hash) => (hash ? v.split(/[\s,]+/) : v.split(',')).map((x) => x.trim()).filter(Boolean);
function showCount(el, c) {
  el.textContent = c.text;
  el.classList.toggle('bad', !!c.bad);
  el.classList.toggle('warn', !c.bad && !!c.warn);
}

function build(kit) {
  const box = $('#pkFields');
  box.innerHTML = FIELDS.map(({ f, label, opts, area }) => {
    let input;
    if (f === 'hashtags') {
      input = Object.entries(PLATS).map(([k, l]) => `<div class="pk-hash"><span class="small muted">${l}</span>
        <input class="pk-val" data-plat="${k}" aria-label="${l} hashtags"><span class="pk-count small" data-plat="${k}"></span></div>`).join('');
    } else if (area) input = `<textarea class="pk-val" rows="6" aria-label="${label}"></textarea>`;
    else input = `<input class="pk-val" aria-label="${label}">`;
    return `<div class="pk-field" data-f="${f}">
      <div class="pk-head"><b>${label}</b>${f === 'hashtags' ? '' : '<span class="pk-count small"></span>'}<span class="spacer"></span>
        <button class="btn sm icon pk-lock" aria-pressed="false"></button>
        <button class="btn sm pk-regen" title="New suggestions for this field">↻</button>
        <button class="btn sm pk-copy" title="Copy">📋</button></div>
      ${opts ? '<div class="chips pk-opts"></div>' : ''}${input}</div>`;
  }).join('');
  const save = new Map();
  for (const row of box.querySelectorAll('.pk-field')) {
    const f = row.dataset.f;
    const send = debounce(() => {
      const c = cid(); if (!c) return;
      let value;
      if (f === 'hashtags') value = Object.fromEntries([...row.querySelectorAll('.pk-val')].map((i) => [i.dataset.plat, splitTags(i.value, true)]));
      else if (f === 'tags') value = splitTags(row.querySelector('.pk-val').value);
      else value = row.querySelector('.pk-val').value;
      kits.edit(c, { [f]: { value } }).then((k) => { if (k && f === 'hook') updateVideoHook(k); });
    }, 700);
    save.set(f, send);
    for (const inp of row.querySelectorAll('.pk-val')) {
      inp.addEventListener('input', () => {
        const k = K.kits.get(cid());
        if (k) showCount(f === 'hashtags' ? row.querySelector(`.pk-count[data-plat=${inp.dataset.plat}]`) : row.querySelector('.pk-count'),
          counter(f, k, inp.value, inp.dataset.plat));
        send();
      });
    }
    row.querySelector('.pk-lock').onclick = () => {
      const k = K.kits.get(cid()); if (!k) return;
      kits.edit(cid(), { [f]: { locked: !k.fields[f].locked } });
    };
    row.querySelector('.pk-regen').onclick = () => kits.regenerate(app, cid(), f);
    row.querySelector('.pk-copy').onclick = () => {
      const vals = [...row.querySelectorAll('.pk-val')].map((i) => i.value);
      kits.copy(f === 'hashtags' ? vals.join(' ').trim() : vals[0], row.querySelector('b').textContent);
    };
    row.querySelector('.pk-opts')?.addEventListener('click', (e) => {
      const b = e.target.closest('[data-i]'); if (!b) return;
      kits.edit(cid(), { [f]: { chosen: +b.dataset.i } }).then((k) => { if (k && f === 'hook') updateVideoHook(k); });
    });
  }
}

/** Picking / typing a hook here also changes the hook text in the video (if the clip has one). */
function updateVideoHook(kit) {
  const p = app.project;
  if (kit.clip_id !== p.clips?.active) return;
  if ((p.texts || []).some((t) => t.role === 'hook') || p.clips?.hook) setVideoHook(app, kit.fields.hook.value);
}

function sync(kit) {
  const job = K.jobs.get(kit.clip_id);
  for (const row of $('#pkFields').querySelectorAll('.pk-field')) {
    const f = row.dataset.f, F = kit.fields[f];
    const lock = row.querySelector('.pk-lock');
    lock.textContent = F.locked ? '🔒' : '🔓';
    lock.setAttribute('aria-pressed', String(!!F.locked));
    lock.title = F.locked ? 'Locked: "Regenerate all" keeps it. Click to unlock.' : 'Not locked: "Regenerate all" may replace it. Click to lock.';
    row.classList.toggle('locked', !!F.locked);
    row.querySelector('.pk-regen').disabled = !!job;
    row.classList.toggle('busy', !!job && (job.what === f || job.what === 'all'));
    const opts = row.querySelector('.pk-opts');
    if (opts) {
      const s = JSON.stringify([F.options, F.chosen]);
      if (opts.dataset.sig !== s) {
        opts.dataset.sig = s;
        opts.innerHTML = F.options.map((o, i) => `<button class="chip${F.chosen === i ? ' on' : ''}" data-i="${i}" title="Use this one">${esc(o)}</button>`).join('');
      }
    }
    for (const inp of row.querySelectorAll('.pk-val')) {
      let v;
      if (f === 'hashtags') v = (F.value[inp.dataset.plat] || []).join(' ');
      else if (f === 'tags') v = F.value.join(', ');
      else v = F.value;
      if (document.activeElement !== inp && inp.value !== v) inp.value = v;
      showCount(f === 'hashtags' ? row.querySelector(`.pk-count[data-plat=${inp.dataset.plat}]`) : row.querySelector('.pk-count'),
        counter(f, kit, inp.value, inp.dataset.plat));
    }
  }
}

function renderPlatform(kit) {
  for (const b of $('#pkPlatTabs').querySelectorAll('[data-plat]')) b.setAttribute('aria-selected', String(b.dataset.plat === plat));
  const P = kit.platforms[plat];
  const s = JSON.stringify([plat, P]);
  if (s === platSig) return;
  platSig = s;
  const block = (key, label, value, limit) => `<div class="pk-out">
      <div class="pk-head"><b>${label}</b><span class="small muted">${limit ? `${chars(value)}/${limit}` : ''}</span><span class="spacer"></span>
      <button class="btn sm" data-copy="${key}" data-label="${label}">📋 Copy</button></div>
      <pre class="pk-pre">${esc(value)}</pre></div>`;
  let h = '';
  if (plat === 'youtube') {
    h = block('title', 'Title', P.title, 100) + block('description', 'Description', P.description, 5000)
      + block('tags', 'Tags', P.tags.join(', '), null);
  } else {
    h = block('caption', 'Caption', P.caption, kit.limits.captions[plat]);
  }
  h += `<div class="row" style="margin-top:8px"><span class="spacer"></span><button class="btn sm" data-copy="all" data-label="${PLATS[plat]} text">📋 Copy all</button></div>`;
  if (P.warnings.length) h += `<ul class="pk-warn">${P.warnings.map((w) => `<li>⚠ ${esc(w)}</li>`).join('')}</ul>`;
  $('#pkPlat').innerHTML = h;
}

/* ---------------- channel profile (dialog) ---------------- */
function initProfile() {
  const dlg = $('#profileDlg');
  const open = async () => {
    try { profile = await api.profile(); } catch (e) { return toast(e.message, 'err'); }
    const f = dlg.querySelector('form');
    for (const [k, v] of Object.entries(profile)) {
      const el = f.elements[k]; if (!el) continue;
      el.value = Array.isArray(v) ? v.join(k === 'banned_words' ? ', ' : ' ') : v;
    }
    $('#profileErr').textContent = '';
    dlg.showModal();
  };
  $('#profileBtn').onclick = open;
  $('#pkProfileBtn').onclick = open;
  $('#profileCancel').onclick = () => dlg.close();
  dlg.querySelector('form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const f = e.target.elements;
    const body = {
      channel_name: f.channel_name.value, niche: f.niche.value, language: f.language.value, tone: f.tone.value,
      cta: f.cta.value, credit_template: f.credit_template.value,
      always_hashtags: f.always_hashtags.value.split(/[\s,]+/).filter(Boolean),
      banned_words: f.banned_words.value.split(',').map((x) => x.trim()).filter(Boolean),
    };
    try {
      profile = await api.saveProfile(body);
      dlg.close();
      renderCredit();
      toast('Channel profile saved. New suggestions use it (↻ Regenerate).', 'ok', 4000);
    } catch (err) { $('#profileErr').textContent = err.message; }
  });
}

async function loadCredit() {
  const sid = app.session.sourceId;
  if (!sid || credit.sid === sid) return;
  credit = { sid, streamer: '', source_link: '' };
  try {
    const [s, p] = await Promise.all([api.sourceStatus(sid), profile ? profile : api.profile()]);
    profile = p;
    Object.assign(credit, { streamer: s.streamer || '', source_link: s.source_link || '' });
    $('#pkStreamer').value = credit.streamer; $('#pkLink').value = credit.source_link;
    renderCredit();
  } catch { /* shown as empty */ }
}

function renderCredit() {
  const tpl = profile?.credit_template || '';
  const need = [...tpl.matchAll(/\{(\w+)\}/g)].map((m) => m[1]);
  const vals = { streamer: $('#pkStreamer').value.trim(), source_link: $('#pkLink').value.trim() };
  const ok = need.every((k) => vals[k]);
  $('#pkCreditPreview').textContent = !tpl ? 'No credit line (Channel profile).'
    : ok ? `Credit line: ${tpl.replace(/\{(\w+)\}/g, (_m, k) => vals[k] || '')}` : 'Fill in both to add the credit line to the description.';
}

/* ---------------- render ---------------- */
export function render() {
  const p = app.project; if (!p) return;
  followMoments();
  loadCredit();
  const ids = clipIds(p), c = cid();
  $('#pkEmpty').classList.toggle('hidden', ids.length > 0);
  $('#pkMain').classList.toggle('hidden', !ids.length);
  $('#pkMainL').classList.toggle('hidden', !ids.length);
  if (!ids.length) return;
  refreshEstimate(ids);
  for (const id of ids) kits.load(id);

  // clips list
  const ls = JSON.stringify([c, ids.map((id) => [id, clipTitle(id), K.kits.get(id)?.basic, K.kits.has(id), K.jobs.get(id)?.progress,
    p.moments.items[id].end - p.moments.items[id].start])]);
  if (ls !== listSig) {
    listSig = ls;
    $('#pkClips').innerHTML = ids.map((id, n) => {
      const k = K.kits.get(id), j = K.jobs.get(id), m = p.moments.items[id];
      const st = j ? `${Math.round(j.progress)}%` : k ? (k.basic ? 'basic' : '✓ AI') : '—';
      return `<button class="pk-clip${id === c ? ' on' : ''}" data-clip="${id}" aria-pressed="${id === c}">
        <b>${String(n + 1).padStart(2, '0')}</b><span class="t">${esc(clipTitle(id) || `Clip at ${fmtTime(m.start)}`)}</span>
        <span class="muted small">${fmtTime(m.end - m.start)}</span><span class="pk-st small${k && !k.basic ? ' ok' : ''}">${st}</span></button>`;
    }).join('');
  }
  const missing = ids.filter((id) => !K.kits.has(id)).length;
  $('#pkAllBtn').disabled = !!batch;
  $('#pkAllBtn').textContent = batch ? `Generating… ${batch.message}`
    : missing ? `✨ Generate for all accepted clips (${missing})` : `↻ Regenerate all clips (${ids.length}) – locked fields stay`;
  $('#pkEstimate').textContent = estimateText();
  $('#pkAllBar').classList.toggle('hidden', !batch);
  if (batch) $('#pkAllBar').querySelector('i').style.width = `${batch.progress}%`;

  thumbCard.render();

  // the open clip's kit
  const kit = c && K.kits.get(c), job = c && K.jobs.get(c);
  $('#pkTitle').textContent = c ? `Clip ${ids.indexOf(c) + 1}: ${clipTitle(c) || ''}` : 'Publish kit';
  $('#pkGen').textContent = job ? job.message : kit ? '↻ Regenerate all' : '✨ Generate kit';
  $('#pkGen').disabled = !c || !!job;
  $('#pkGen').title = kit ? 'New suggestions for every field that is not locked 🔒' : 'Ask the AI (or the basic templates) for this clip';
  $('#pkBadge').textContent = kit ? (kit.basic ? 'basic suggestions' : `AI · ${kit.model || kit.provider}`) : '';
  $('#pkBadge').classList.toggle('hidden', !kit);
  $('#pkNote').classList.toggle('hidden', !kit?.note);
  $('#pkNote').textContent = kit?.note ? `ℹ ${kit.note}` : '';
  $('#pkNone').classList.toggle('hidden', !!kit || !c);
  $('#pkFields').classList.toggle('hidden', !kit);
  $('#pkPlatCard').classList.toggle('hidden', !kit);
  if (!kit) { builtFor = ''; return; }
  if (builtFor !== c) { builtFor = c; build(kit); platSig = ''; }
  sync(kit);
  renderPlatform(kit);
}

export function footer() {
  return info.transcript ? 'Suggestions are made from the clip\'s transcript · edits are saved right away'
    : 'Tip: Smart mode (or captions) gives the AI the words of the clip';
}
