// Captions tab: generate (faster-whisper on the server), style, group, tools, edit chunks, download SRT/VTT.
// Everything is in project.captions and goes through app.store.set() -> undo + autosave.

import { api } from '../api.js';
import { Boxes } from '../boxes.js';
import { editChunkText, findReplace, groupWords, mergeChunks, setChunkTime, splitChunk } from '../captions-core.js';
import { PRESETS, captionBox, displayChunks, newCaptions } from '../captions-view.js';
import { info as clipInfo } from '../clips.js';
import { CFG } from '../project.js';
import { outSize } from '../preview.js';
import { FONTS } from '../text.js';
import { $, clamp, fmtTime, setVal, toast } from '../ui.js';

const LANGS = { auto: 'Auto-detect', en: 'English', hi: 'Hindi', es: 'Spanish', fr: 'French', de: 'German', pt: 'Portuguese',
                it: 'Italian', ar: 'Arabic', bn: 'Bengali', ur: 'Urdu', ta: 'Tamil', te: 'Telugu', mr: 'Marathi', ja: 'Japanese',
                ko: 'Korean', zh: 'Chinese', ru: 'Russian', tr: 'Turkish', id: 'Indonesian' };
const MODELS = { tiny: 'Tiny – fastest (75 MB)', base: 'Base – fast (145 MB)', small: 'Small – good (480 MB)', medium: 'Medium – best, slow (1.5 GB)' };
const LOW = 0.6;   // words below this confidence are highlighted for checking

let app = null, boxes = null, dragStart = null, job = null, builtSig = '';
const cap = () => app.project?.captions;
const outWH = () => { const i = app.videoInfo(); return outSize(app.project.output.format, i.width, i.height); };
const set = (fn, key) => app.store.set((p) => { p.captions ||= newCaptions(); fn(p.captions, p); }, { key });

export function init(a) {
  app = a;
  boxes = new Boxes($('#pvOv'), {
    onSelect: () => { app.session.tab = 'captions'; app.render(); },
    onDrag: (id, dx, dy, { resize, gesture, first }) => {
      const st = cap().style;
      if (first) { dragStart = { y: st.y, size: st.size }; return; }
      set((c) => {
        if (resize) c.style.size = Math.round(clamp(dragStart.size * (1 + dy * 4), CFG.text.size_min, 200));
        else c.style.y = clamp(dragStart.y + dy, 0.05, 0.95);
      }, gesture);
    },
  });
}

/* ---------------- generating ---------------- */
async function generate() {
  const s = app.session, p = app.project;
  if (s.upload.state !== 'done') return toast('Captions can be made when the upload is finished.', 'warn');
  const lang = $('#capLang').value, model = $('#capModel').value;
  job = { state: 'running', progress: 0, message: 'Starting…' };
  render();
  try {
    const r = await fetch(`/api/sources/${s.sourceId}/transcribe`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ start: +p.start.toFixed(3), end: +p.end.toFixed(3), language: lang, model }),
    });
    if (!r.ok) throw new Error((await r.json()).detail);
    const { id } = await r.json();
    let j;
    for (;;) {
      j = await api.job(id);
      job = { state: 'running', progress: j.progress, message: j.message || 'Working…' };
      render();
      if (j.status === 'done' || j.status === 'error') break;
      await new Promise((res) => setTimeout(res, 600));
    }
    if (j.status === 'error') throw new Error(j.error);
    const res = j.result;
    if (!res.words.length) throw new Error('No speech was found in this clip');
    set((c) => {
      c.words = res.words; c.language = res.language; c.model = res.model; c.visible = true;
      c.fromTranscript = !!res.from_transcript;   // cut from the cached whole-video transcript (clips.js)
      c.chunks = groupWords(res.words, c.settings);
      if (res.language === 'hi' && !FONTS[c.style.font]?.scripts.includes('devanagari')) {
        Object.assign(c.style, PRESETS.hindi_bold.style); c.style.preset = 'hindi_bold';   // Hindi needs its font
      }
    });
    job = null;
    toast(`${res.words.length} words ${res.from_transcript ? 'from the saved transcript – no new transcription' : 'found'} (${LANGS[res.language] || res.language}).`, 'ok');
  } catch (e) {
    job = { state: 'error', message: e.message };
    toast(`Captions failed: ${e.message}`, 'err', 7000);
  }
  render();
}

async function download(format) {
  const p = app.project, [W] = outWH();
  const { captionsSpec } = await import('../captions-view.js');
  const spec = captionsSpec({ ...cap(), visible: true }, W);
  if (!spec) return;
  const r = await fetch('/api/captions/export', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ format, start: p.start, end: p.end, chunks: spec.chunks }) });
  if (!r.ok) return toast((await r.json()).detail, 'err');
  const a = document.createElement('a');
  a.href = URL.createObjectURL(await r.blob()); a.download = `captions.${format}`; a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}

/* ---------------- the panel ---------------- */
function build() {
  const c = cap(), panel = $('#capPanel');
  const opts = (o, v) => Object.entries(o).map(([k, l]) => `<option value="${k}"${k === v ? ' selected' : ''}>${l}</option>`).join('');
  const has = !!c?.chunks.length;
  const st = c?.style || newCaptions().style;
  let h = `<div class="section">
    <div class="grid2 field"><div><label class="lbl">Language</label><select id="capLang">${opts(LANGS, c?.language || 'auto')}</select></div>
      <div><label class="lbl">Model</label><select id="capModel">${opts(MODELS, c?.model || 'small')}</select></div></div>
    <button class="btn ${has ? '' : 'primary'} block" id="capGen">🎙 ${has ? 'Generate again' : 'Generate captions'}</button>
    <div id="capJob" class="hidden" style="margin-top:8px"><div class="bar"><i></i></div><div class="muted small" id="capMsg" style="margin-top:4px"></div></div>
    <div class="hint">${clipInfo.transcript ? `This video already has a transcript (Auto Clips, ${clipInfo.transcript.model || 'whisper'} model): its words are used – no new transcription.`
      : 'Only the clip is transcribed, on this server (nothing is sent to the cloud). The first time a model is downloaded.'}</div>
  </div>`;
  if (has) {
    h += `<div class="section"><div class="row"><label class="check"><input id="capOn" type="checkbox"> Show captions</label>
        <span class="spacer"></span><button class="btn sm" id="capSrt">⬇ .srt</button><button class="btn sm" id="capVtt">⬇ .vtt</button></div></div>
      <div class="section"><h3>Style</h3><div class="presets" id="capPresets"></div>
      <div class="grid2 field" style="margin-top:10px">
        <div><label class="lbl">Font</label><select data-s="font">${opts(Object.fromEntries(Object.values(FONTS).map((f) => [f.id, f.label])), st.font)}</select></div>
        <div><label class="lbl">Size (px)</label><input data-s="size" type="number" min="${CFG.text.size_min}" max="200" step="1"></div>
        <div><label class="lbl">Highlight</label><select data-s="mode">${opts({ highlight: 'Current word coloured', karaoke: 'Karaoke fill', plain: 'None' }, st.mode)}</select></div>
        <div><label class="lbl">Word animation</label><select data-s="anim">${opts({ none: 'None', pop: 'Pop', bounce: 'Bounce' }, st.anim)}</select></div>
      </div>
      <div class="field inline"><div><label class="lbl">Text</label><input data-s="color" type="color"></div>
        <div><label class="lbl">Active word</label><input data-s="active_color" type="color"></div>
        <div><label class="lbl">Outline</label><input data-s="outline_color" type="color"></div>
        <div><label class="lbl">Outline px</label><input data-s="outline_width" type="number" min="0" max="${CFG.text.outline_max}" step="1"></div></div>
      <div class="field"><label class="check"><input data-s="shadowOn" type="checkbox"> Shadow</label>
        ${st.shadowOn ? `<div class="inline" style="margin-top:6px"><input data-s="shadow_color" type="color"><div><label class="lbl">Distance px</label><input data-s="shadow_distance" type="number" min="0" max="${CFG.text.shadow_max}"></div></div>` : ''}</div>
      <div class="field"><label class="check"><input data-s="boxOn" type="checkbox"> Box behind each line</label>
        ${st.boxOn ? `<div class="inline" style="margin-top:6px"><input data-s="box_color" type="color"><div><label class="lbl">Padding px</label><input data-s="box_padding" type="number" min="0" max="60"></div>
        <div><label class="lbl">Opacity <span class="val" data-v="box_opacity"></span></label><input data-s="box_opacity" data-pct type="range" min="0" max="100"></div></div>` : ''}</div>
      <div class="field"><span class="lbl">Position</span><div class="seg" id="capPos">
        <label><input type="radio" name="cappos" value="0.18">Top</label><label><input type="radio" name="cappos" value="0.5">Middle</label>
        <label><input type="radio" name="cappos" value="0.75">Bottom</label></div>
        <div class="hint">Or drag the captions up / down on the preview (corner = size).</div></div>
      <div class="field"><label class="lbl">Max width <span class="val" data-v="max_width"></span></label><input data-s="max_width" data-pct type="range" min="30" max="100"></div>
      </div>
      <div class="section"><h3>Grouping</h3>
        <div class="seg field" id="capBy"><label><input type="radio" name="capby" value="words">Max words</label><label><input type="radio" name="capby" value="chars">Max characters</label></div>
        <div class="inline field"><input id="capMax" type="range"><span class="val mono" id="capMaxV" style="flex:none;width:30px"></span>
          <button class="btn sm" id="capRegroup" style="flex:none">Apply</button></div>
        <div class="hint">New chunks start after a pause (0.4 s) or punctuation. "Apply" rebuilds them from the transcript (your text edits are lost – Ctrl+Z undoes it).</div>
      </div>
      <div class="section"><h3>Tools</h3>
        <div class="inline field"><input id="capFind" type="text" placeholder="Find"><input id="capRepl" type="text" placeholder="Replace with">
          <button class="btn sm" id="capReplace" style="flex:none">Replace all</button></div>
        <label class="check field"><input data-t="uppercase" type="checkbox"> UPPERCASE</label>
        <label class="check field"><input data-t="removeFillers" type="checkbox"> Remove filler words (um, uh, matlab…)</label>
        <div class="field"><label class="lbl">Censor (comma separated, shown as ****)</label><input data-t="censor" type="text" placeholder="word1, word2"></div>
      </div>
      <div class="section"><div class="row"><h3 style="margin:0">Captions</h3><span class="muted small" id="capCount"></span><span class="spacer"></span>
        <button class="btn sm" id="capRemove">Remove all</button></div>
        <div class="cap-list" id="capList"></div>
        <div class="hint">Click a line to jump there. <span class="lowc">Underlined</span> words may be wrong. Drag on a time to change it.</div></div>`;
  }
  panel.innerHTML = h;

  $('#capGen').onclick = generate;
  if (!has) return;
  $('#capOn').onchange = (e) => set((x) => { x.visible = e.target.checked; });
  $('#capSrt').onclick = () => download('srt');
  $('#capVtt').onclick = () => download('vtt');
  const pr = $('#capPresets');
  for (const [k, v] of Object.entries(PRESETS)) {
    const b = document.createElement('button');
    b.className = 'btn'; b.dataset.preset = k; b.textContent = v.label;
    b.onclick = () => set((x) => { Object.assign(x.style, v.style); x.style.preset = k; x.tools.uppercase = v.uppercase; });
    pr.appendChild(b);
  }
  panel.querySelectorAll('[data-s]').forEach((el) => {
    const k = el.dataset.s, live = el.type === 'color' || el.type === 'range';
    el.addEventListener(live ? 'input' : 'change', () => {
      const v = el.type === 'checkbox' ? el.checked : el.type === 'range' ? el.value / 100
        : el.type === 'number' ? clamp(+el.value || 0, +el.min, +el.max) : el.value;
      set((x) => { x.style[k] = v; x.style.preset = null; }, `caps:${k}`);
    });
  });
  panel.querySelectorAll('input[name=cappos]').forEach((el) => el.addEventListener('change', () => set((x) => { x.style.y = +el.value; })));
  panel.querySelectorAll('input[name=capby]').forEach((el) => el.addEventListener('change', () => set((x) => { x.settings.by = el.value; })));
  $('#capMax').addEventListener('input', (e) => set((x) => {
    if (x.settings.by === 'words') x.settings.maxWords = +e.target.value; else x.settings.maxChars = +e.target.value;
  }, 'capmax'));
  $('#capRegroup').onclick = () => set((x) => { x.chunks = groupWords(x.words, x.settings); });
  $('#capReplace').onclick = () => {
    const f = $('#capFind').value;
    let n = 0;
    set((x) => { const r = findReplace(x.chunks, f, $('#capRepl').value); x.chunks = r.chunks; n = r.count; });
    toast(n ? `Replaced ${n} time${n === 1 ? '' : 's'}` : `“${f}” not found`, n ? 'ok' : 'warn');
  };
  panel.querySelectorAll('[data-t]').forEach((el) => {
    const k = el.dataset.t;
    el.addEventListener(el.type === 'checkbox' ? 'change' : 'input', () => set((x) => { x.tools[k] = el.type === 'checkbox' ? el.checked : el.value; }, `capt:${k}`));
  });
  $('#capRemove').onclick = () => { set((x, p) => { p.captions = null; }); toast('Captions removed. Ctrl+Z brings them back.', 'info'); };
}

/* ---------------- the chunk list ---------------- */
function scrubbable(el, chunkId, which) {
  // drag left/right on a time to change it (0.01 s per px), or type into it
  el.addEventListener('pointerdown', (e) => {
    if (document.activeElement === el) return;
    const x0 = e.clientX, v0 = +el.value, key = `capt:${chunkId}:${which}:${Date.now()}`;
    let moved = false;
    const move = (ev) => {
      const dv = (ev.clientX - x0) * 0.01;
      if (Math.abs(ev.clientX - x0) > 3) moved = true;
      if (moved) set((x) => { x.chunks = x.chunks.map((c) => (c.id === chunkId ? setChunkTime(c, which, Math.max(0, v0 + dv)) : c)); }, key);
    };
    const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up); if (moved) el.blur(); };
    window.addEventListener('pointermove', move); window.addEventListener('pointerup', up);
  });
  el.addEventListener('change', () => set((x) => { x.chunks = x.chunks.map((c) => (c.id === chunkId ? setChunkTime(c, which, Math.max(0, +el.value || 0)) : c)); }));
}

function renderList() {
  const c = cap(), list = $('#capList');
  if (!list) return;
  const t = app.media.time;
  const sig = JSON.stringify(c.chunks.map((x) => [x.id, x.start, x.end, x.words.map((w) => w.text).join(' ')]));
  if (list.dataset.sig !== sig) {
    list.dataset.sig = sig;
    list.innerHTML = '';
    c.chunks.forEach((ch, i) => {
      const row = document.createElement('div');
      row.className = 'cap-row'; row.dataset.id = ch.id;
      row.innerHTML = `<div class="cap-t"><input class="t" data-w="start" type="number" step="0.1" title="Start (drag or type)">
        <input class="t" data-w="end" type="number" step="0.1" title="End (drag or type)"></div>
        <div class="cap-words" tabindex="0" title="Click to edit"></div>
        <div class="cap-btns"><button class="btn sm" data-a="split" title="Split in two">✂</button>
        <button class="btn sm" data-a="merge" title="Join with the next" ${i === c.chunks.length - 1 ? 'disabled' : ''}>⤓</button>
        <button class="btn sm" data-a="del" title="Delete">✕</button></div>`;
      row.querySelector('[data-w=start]').value = ch.start.toFixed(2);
      row.querySelector('[data-w=end]').value = ch.end.toFixed(2);
      const words = row.querySelector('.cap-words');
      for (const w of ch.words) {
        const sp = document.createElement('span');
        sp.textContent = w.text + ' ';
        if ((w.prob ?? 1) < LOW) { sp.className = 'lowc'; sp.title = `Not sure (${Math.round(w.prob * 100)}%)`; }
        words.appendChild(sp);
      }
      // click the words -> edit them as text (timing is kept)
      const edit = () => {
        if (words.querySelector('input')) return;
        const inp = document.createElement('input');
        inp.type = 'text'; inp.className = 'cap-edit'; inp.value = ch.words.map((w) => w.text).join(' ');
        words.replaceChildren(inp); inp.focus(); inp.select();
        let done = false;
        const commit = (save) => {
          if (done) return; done = true;
          if (save && inp.value.trim() !== ch.words.map((w) => w.text).join(' ')) {
            set((x) => { x.chunks = x.chunks.map((cc) => (cc.id === ch.id ? editChunkText(cc, inp.value) : cc)).filter((cc) => cc.words.length); });
          } else { list.dataset.sig = ''; renderList(); }
        };
        inp.addEventListener('keydown', (e) => { if (e.key === 'Enter') commit(true); if (e.key === 'Escape') commit(false); e.stopPropagation(); });
        inp.addEventListener('blur', () => commit(true));
      };
      words.addEventListener('click', (e) => { e.stopPropagation(); edit(); });
      words.addEventListener('keydown', (e) => { if (e.key === 'Enter') edit(); });
      row.addEventListener('click', () => { app.media.pause(); app.media.seek(ch.start + 0.01); });
      row.querySelectorAll('input.t').forEach((el) => { el.addEventListener('click', (e) => e.stopPropagation()); scrubbable(el, ch.id, el.dataset.w); });
      row.querySelectorAll('[data-a]').forEach((b) => b.addEventListener('click', (e) => {
        e.stopPropagation();
        set((x) => {
          const k = x.chunks.findIndex((cc) => cc.id === ch.id);
          if (b.dataset.a === 'del') x.chunks.splice(k, 1);
          else if (b.dataset.a === 'split') x.chunks.splice(k, 1, ...splitChunk(x.chunks[k]));
          else if (k + 1 < x.chunks.length) x.chunks.splice(k, 2, mergeChunks(x.chunks[k], x.chunks[k + 1]));
        });
      }));
      list.appendChild(row);
    });
  }
  // the chunk being shown right now
  for (const row of list.children) {
    const ch = c.chunks.find((x) => x.id === row.dataset.id);
    const on = !!ch && t >= ch.start && t < ch.end;
    if (row.classList.contains('on') !== on) {
      row.classList.toggle('on', on);
      if (on && !app.media.paused) row.scrollIntoView({ block: 'nearest' });
    }
  }
  $('#capCount').textContent = `${c.chunks.length}`;
}

export function render() {
  if (!app?.project) return;
  const c = cap();
  const sig = `${!!c?.chunks.length}|${c?.style.shadowOn}|${c?.style.boxOn}|${!!clipInfo.transcript}`;
  if (sig !== builtSig || !$('#capGen')) { builtSig = sig; build(); }
  // job progress
  const jb = $('#capJob');
  jb.classList.toggle('hidden', !job);
  $('#capGen').disabled = job?.state === 'running';
  if (job) {
    jb.querySelector('.bar i').style.width = `${job.state === 'running' ? job.progress : 0}%`;
    $('#capMsg').textContent = job.state === 'error' ? `❌ ${job.message}` : job.message;
  }
  if (!c?.chunks.length) return;
  const st = c.style, panel = $('#capPanel');
  $('#capOn').checked = c.visible;
  panel.querySelectorAll('#capPresets [data-preset]').forEach((b) => b.classList.toggle('primary', b.dataset.preset === st.preset));
  panel.querySelectorAll('[data-s]').forEach((el) => {
    const k = el.dataset.s;
    if (el.type === 'checkbox') el.checked = !!st[k];
    else if (el.type === 'range') { setVal(el, Math.round(st[k] * 100)); const v = panel.querySelector(`[data-v=${k}]`); if (v) v.textContent = `${Math.round(st[k] * 100)}%`; }
    else setVal(el, st[k]);
  });
  panel.querySelectorAll('input[name=cappos]').forEach((el) => { el.checked = Math.abs(+el.value - st.y) < 0.03; });
  panel.querySelectorAll('input[name=capby]').forEach((el) => { el.checked = el.value === c.settings.by; });
  const mx = $('#capMax'), byWords = c.settings.by === 'words';
  mx.min = byWords ? 1 : 8; mx.max = byWords ? 5 : 40;
  setVal(mx, byWords ? c.settings.maxWords : c.settings.maxChars);
  $('#capMaxV').textContent = byWords ? c.settings.maxWords : c.settings.maxChars;
  panel.querySelectorAll('[data-t]').forEach((el) => { if (el.type === 'checkbox') el.checked = !!c.tools[el.dataset.t]; else setVal(el, c.tools[el.dataset.t]); });
  renderList();
}

/** Every frame: the draggable caption block on the preview + which chunk is active in the list. */
export function frame(pvRect) {
  const c = cap();
  const show = c?.visible && c.chunks.length && app.session.tab === 'captions';
  boxes.place(pvRect);
  if (!show) { boxes.sync([], null); return; }
  const [W, H] = outWH();
  boxes.sync([{ id: 'cap', name: 'Captions', ...captionBox(c, W, H, app.media.time) }], 'cap');
  if (app.session.tab === 'captions' && $('#capList')) renderList();
}

export function footerHint() {
  const c = cap();
  return c?.chunks.length ? `${displayChunks(c).length} captions · ${fmtTime(app.project.end - app.project.start)} clip` : '';
}
