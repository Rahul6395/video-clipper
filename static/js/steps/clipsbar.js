// The Clips bar at the top of Adjust (only when Auto Clips has accepted moments):
// one chip per clip (number, title, length), ◀ ▶, the active clip's start / end,
// "AI hook as a text" and "Apply to all clips". The clip logic itself is in ../clips.js.

import { applyToAll, clipIds, clipTitle, info, setHook, switchTo } from '../clips.js';
import { $, fmtTime, setVal, toast } from '../ui.js';
import { setEnd, setStart } from './moments.js';

let app = null, sig = '';

export function init(a) {
  app = a;
  $('#clipPrev').onclick = () => step(-1);
  $('#clipNext').onclick = () => step(1);
  $('#clipHook').addEventListener('change', (e) => {
    setHook(app, e.target.checked);
    toast(e.target.checked ? 'Hook text added to every clip (Text tab)' : 'Hook text removed from every clip', 'info');
  });
  $('#applyAll').onclick = () => {
    const n = clipIds(app.project).length;
    applyToAll(app);
    toast(`This clip's look was copied to all ${n} clips. Each keeps its own times, caption words and hook text. Ctrl+Z to undo.`, 'ok', 5000);
  };
  $('#clipStart').addEventListener('change', (e) => setStart(app, +e.target.value, true));
  $('#clipEnd').addEventListener('change', (e) => setEnd(app, +e.target.value, true));
  $('#clipChips').addEventListener('click', (e) => {
    const b = e.target.closest('[data-clip]');
    if (b) open(b.dataset.clip);
  });
}

function open(id) {
  switchTo(app, id);
  app.session.selText = null; app.session.selected = null; app.session.selRegion = null;
  app.media.pause();
  app.media.seek(app.project.start);
}

function step(dir) {
  const ids = clipIds(app.project), i = ids.indexOf(app.project.clips?.active);
  const j = Math.min(ids.length - 1, Math.max(0, i + dir));
  if (ids[j]) open(ids[j]);
}

export function render() {
  const p = app.project, ids = clipIds(p);
  $('#clipsBar').classList.toggle('hidden', !ids.length);
  if (!ids.length) return;
  const active = p.clips.active, i = ids.indexOf(active);
  const s = `${ids.join(',')}|${active}|` + ids.map((id) => `${p.moments.items[id].start}-${p.moments.items[id].end}:${clipTitle(id)}`).join(',');
  if (s !== sig) {
    sig = s;
    const box = $('#clipChips');
    box.innerHTML = '';
    ids.forEach((id, n) => {
      const m = p.moments.items[id], b = document.createElement('button');
      b.className = 'clip-chip' + (id === active ? ' on' : '');
      b.dataset.clip = id;
      b.setAttribute('aria-pressed', String(id === active));
      b.innerHTML = '<b></b><span class="t"></span><span class="muted small"></span>';
      b.children[0].textContent = String(n + 1).padStart(2, '0');
      b.children[1].textContent = clipTitle(id) || `Clip at ${fmtTime(m.start)}`;
      b.children[2].textContent = fmtTime(m.end - m.start);
      b.title = `${clipTitle(id)}\n${fmtTime(m.start)} → ${fmtTime(m.end)}`;
      box.appendChild(b);
    });
    box.querySelector('.on')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }
  $('#clipsCount').textContent = `${i + 1} of ${ids.length}`;
  $('#clipPrev').disabled = i <= 0;
  $('#clipNext').disabled = i >= ids.length - 1;
  $('#clipHook').checked = !!p.clips.hook;
  setVal($('#clipStart'), p.start.toFixed(2));
  setVal($('#clipEnd'), p.end.toFixed(2));
  const len = p.end - p.start, st = info.settings;
  const bad = st && (len < st.min_len - 0.05 || len > st.max_len + 0.05);
  $('#clipLenInfo').textContent = fmtTime(len) + (bad ? ` – must be ${st.min_len}–${st.max_len} s, not saved to the moment` : '');
  $('#clipLenInfo').classList.toggle('warn-text', !!bad);
}
