// Overlay library (Adjust step, left column): ready-made packs from /overlays/packs.json.
// Category chips, tier chips with counts, search, pack covers -> "Selected: <pack>" item grid.
// Clicking an item adds it as an image layer (type "overlay", referenced by id – never a file path).

import { CFG } from '../project.js';
import { $, toast } from '../ui.js';
import { addOverlay } from './layers.js';

let DATA = null;
const view = { cat: 'All', tier: 'All', q: '', pack: null };
const TIER_LABEL = { free: 'Free', pro: 'Pro', ultra: 'Ultra' };

export const overlayUrl = (file) => `/overlays/${file}`;
const unlocked = (tier) => CFG.overlays?.all_tiers_unlocked !== false || tier === 'free';

export async function init() {
  try {
    DATA = await fetch('/overlays/packs.json').then((r) => r.json());
  } catch { $('#ovLib').classList.add('hidden'); return; }
  $('#ovSearch').addEventListener('input', (e) => { view.q = e.target.value.trim().toLowerCase(); render(); });
  $('#ovBack').onclick = () => { view.pack = null; render(); };
  render();
}

const packsInView = () => DATA.packs.filter((p) => (view.cat === 'All' || p.category === view.cat));

function chip(label, count, on, onClick) {
  const b = document.createElement('button');
  b.className = 'chip' + (on ? ' on' : '');
  b.innerHTML = `<span></span>${count != null ? `<span class="n">${count}</span>` : ''}`;
  b.firstChild.textContent = label;
  b.onclick = onClick;
  return b;
}

function itemButton(item, pack) {
  const b = document.createElement('button');
  const ok = unlocked(pack.tier);
  b.className = 'item-btn' + (ok ? '' : ' locked');
  b.title = `${item.name}${item.animated ? ' (animated)' : ''}${ok ? '' : ` – needs ${TIER_LABEL[pack.tier]}`}`;
  b.innerHTML = `<img loading="lazy" alt=""><span></span>${item.animated ? '<i class="anim">▶</i>' : ''}${ok ? '' : '<i class="anim" style="left:auto;right:4px">🔒</i>'}`;
  b.querySelector('img').src = overlayUrl(item.thumb);
  b.querySelector('span').textContent = item.name;
  b.onclick = () => {
    if (!ok) return toast(`“${item.name}” is in the ${TIER_LABEL[pack.tier]} pack.`, 'warn');
    addOverlay(item);
  };
  return b;
}

export function render() {
  if (!DATA) return;
  // categories
  const cats = $('#ovCats');
  cats.innerHTML = '';
  for (const c of ['All', ...DATA.categories]) cats.appendChild(chip(c, null, view.cat === c, () => { view.cat = c; view.pack = null; render(); }));
  // tiers, with how many items each has in the chosen category
  const tiers = $('#ovTiers'), inCat = packsInView();
  const count = (t) => inCat.filter((p) => t === 'All' || p.tier === t).reduce((n, p) => n + p.items.length, 0);
  tiers.innerHTML = '';
  for (const t of ['All', 'ultra', 'pro', 'free']) {
    tiers.appendChild(chip(t === 'All' ? 'All' : TIER_LABEL[t], count(t), view.tier === t, () => { view.tier = t; view.pack = null; render(); }));
  }
  const packs = inCat.filter((p) => view.tier === 'All' || p.tier === view.tier);
  const grid = $('#ovPacks'), sel = $('#ovSelected'), items = $('#ovItems');

  // searching: show matching items from every pack in view
  if (view.q) {
    grid.classList.add('hidden'); sel.classList.remove('hidden');
    items.innerHTML = '';
    let n = 0;
    for (const p of packs) for (const it of p.items) {
      if (`${it.name} ${it.tags} ${p.name}`.toLowerCase().includes(view.q)) { items.appendChild(itemButton(it, p)); n++; }
    }
    $('#ovSelLabel').textContent = `${n} result${n === 1 ? '' : 's'} for “${view.q}”`;
    $('#ovBack').classList.add('hidden');
    if (!n) items.innerHTML = '<div class="muted small" style="padding:8px">Nothing found</div>';
    $('#ovCount').textContent = '';
    return;
  }
  $('#ovBack').classList.remove('hidden');
  const pack = view.pack && DATA.packs.find((p) => p.id === view.pack);
  grid.classList.toggle('hidden', !!pack); sel.classList.toggle('hidden', !pack);
  $('#ovCount').textContent = `${packs.length} pack${packs.length === 1 ? '' : 's'}`;
  if (pack) {
    $('#ovSelLabel').innerHTML = 'Selected: <b></b>';
    $('#ovSelLabel b').textContent = `${pack.name} · ${pack.items.length} items`;
    items.innerHTML = '';
    for (const it of pack.items) items.appendChild(itemButton(it, pack));
    return;
  }
  grid.innerHTML = '';
  for (const p of packs) {
    const b = document.createElement('button');
    b.className = 'pack-card';
    b.innerHTML = `<div class="cov"><img loading="lazy" alt=""></div><b></b><span class="muted"></span><span class="tier ${p.tier}"></span>`;
    b.querySelector('img').src = overlayUrl(p.cover);
    b.querySelector('b').textContent = p.name;
    b.querySelector('.muted').textContent = `${p.category} · ${p.items.length}`;
    b.querySelector('.tier').textContent = TIER_LABEL[p.tier] + (unlocked(p.tier) ? '' : ' 🔒');
    b.onclick = () => { view.pack = p.id; render(); };
    grid.appendChild(b);
  }
  if (!packs.length) grid.innerHTML = '<div class="muted small">No packs here</div>';
}
