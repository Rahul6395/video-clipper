// The "Hook" section at the top of Adjust → Text (only for Auto Clips clips):
// the clip's 5 suggested hooks as chips. Clicking one puts it in the video as a big text
// (added, or replacing the old hook text): pop-in, first 3 s or the whole clip, between the bands
// on facecam + game layouts, else at the top. Its words can be edited like any text.

import { applyHookStyle, clipIds, hookLine, isHook, setHookTiming, setVideoHook } from '../clips.js';
import * as kits from '../publish-kit.js';
import { $, toast } from '../ui.js';
import { select as selectText } from './texts.js';

let app = null, sig = '';

export function init(a) {
  app = a;
  $('#hookSuggest').onclick = () => {
    const cid = app.project.clips?.active;
    if (!cid) return;
    if (kits.K.kits.has(cid)) kits.regenerate(app, cid, 'hook'); else kits.generate(app, cid);
  };
  $('#hookAll').onclick = () => {
    applyHookStyle(app);
    toast('Hook style, place and timing copied to every clip – each keeps its own words. Ctrl+Z to undo.', 'ok', 5000);
  };
  for (const r of document.querySelectorAll('input[name=hooktime]')) {
    r.addEventListener('change', () => setHookTiming(app, r.value === 'whole' ? null : 3));
  }
  $('#hookChips').addEventListener('click', (e) => {
    const b = e.target.closest('[data-hook]');
    if (b) pick(b.dataset.hook, b.dataset.i == null ? null : +b.dataset.i);
  });
  kits.onChange(() => { sig = ''; if (app.session.step === 3) render(); });
}

function pick(text, i) {
  const cid = app.project.clips?.active;
  setVideoHook(app, text);
  const t = (app.project.texts || []).find(isHook);
  if (t) selectText(t.id);
  if (cid && i != null && kits.K.kits.has(cid)) kits.edit(cid, { hook: { chosen: i } });
}

/** The hooks to show: the kit's, else the moment's own AI hook / title. */
function hooks(cid) {
  const kit = kits.K.kits.get(cid);
  if (kit) return kit.fields.hook.options.map((text, i) => ({ text, i, chosen: kit.fields.hook.chosen === i }));
  return [{ text: hookLine(cid), i: null, chosen: false }];
}

export function render() {
  const p = app.project, cid = p?.clips?.active;
  const on = !!cid && clipIds(p).includes(cid);
  $('#hookBox').classList.toggle('hidden', !on);
  if (!on) return;
  kits.load(cid);
  const job = kits.K.jobs.get(cid);
  const cur = (p.texts || []).find(isHook);
  const list = hooks(cid);
  const s = JSON.stringify([cid, list, cur?.text, !!job]);
  if (s !== sig) {
    sig = s;
    const box = $('#hookChips');
    box.innerHTML = '';
    for (const h of list) {
      const b = document.createElement('button');
      b.className = 'chip hook-chip' + (cur && cur.text === h.text ? ' on' : '');
      b.dataset.hook = h.text;
      if (h.i != null) b.dataset.i = h.i;
      b.textContent = h.text;
      b.title = 'Put this hook in the video';
      box.appendChild(b);
    }
  }
  const has = kits.K.kits.has(cid);
  $('#hookSuggest').disabled = !!job;
  $('#hookSuggest').textContent = job ? `${job.message}` : has ? '↻ New hooks' : '✨ Suggest 5 hooks';
  for (const r of document.querySelectorAll('input[name=hooktime]')) {
    r.disabled = !cur;
    r.checked = cur ? (r.value === 'whole' ? !cur.hookSecs : !!cur.hookSecs) : false;
  }
  $('#hookAll').disabled = !cur || clipIds(p).length < 2;
}
