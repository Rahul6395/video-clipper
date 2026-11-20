// Emoji picker: search + categories + a grid. Picking an emoji calls onPick(emoji).
// The list comes from /emoji/emoji.json (made by tools/make_emoji.py, Noto Emoji images).
// Emoji become stickers (image layers) – libass can't draw colour emoji inside text.

let DATA = null;
let pop = null;

export async function loadEmoji() {
  if (!DATA) DATA = await fetch('/emoji/emoji.json').then((r) => r.json());
  return DATA;
}
export const emojiById = (id) => DATA?.emoji.find((e) => e.id === id);
export const emojiUrl = (id) => `/emoji/${id}.png`;

export async function openEmojiPicker(anchor, onPick) {
  await loadEmoji();
  closeEmojiPicker();
  pop = document.createElement('div');
  pop.className = 'emoji-pop';
  pop.setAttribute('role', 'dialog');
  pop.setAttribute('aria-label', 'Choose an emoji');
  pop.innerHTML = `<input type="search" placeholder="Search emoji (fire, laugh, game…)" aria-label="Search emoji">
    <div class="emoji-cats"></div><div class="emoji-grid" role="listbox"></div>
    <div class="hint" style="margin:6px 2px 0">Added as a sticker you can move and resize · Noto Emoji (Apache 2.0)</div>`;
  document.body.appendChild(pop);

  const search = pop.querySelector('input'), cats = pop.querySelector('.emoji-cats'), grid = pop.querySelector('.emoji-grid');
  let cat = 'All';
  const show = () => {
    const q = search.value.trim().toLowerCase();
    const list = DATA.emoji.filter((e) => (cat === 'All' || e.category === cat) && (!q || e.keywords.includes(q)));
    grid.innerHTML = list.length ? '' : '<div class="muted small" style="padding:10px">No emoji found</div>';
    for (const e of list) {
      const b = document.createElement('button');
      b.className = 'emoji-btn'; b.title = e.keywords; b.setAttribute('aria-label', e.name);
      b.innerHTML = `<img loading="lazy" src="/emoji/thumbs/${e.id}.png" alt="">`;
      b.onclick = () => { onPick(e); closeEmojiPicker(); };
      grid.appendChild(b);
    }
  };
  for (const c of ['All', ...DATA.categories]) {
    const b = document.createElement('button');
    b.className = 'chip' + (c === cat ? ' on' : ''); b.textContent = c;
    b.onclick = () => { cat = c; cats.querySelectorAll('.chip').forEach((x) => x.classList.toggle('on', x === b)); show(); };
    cats.appendChild(b);
  }
  search.addEventListener('input', show);
  show();

  // place it under the button, inside the window
  const r = anchor.getBoundingClientRect(), pw = Math.min(360, innerWidth - 16);
  pop.style.width = `${pw}px`;
  pop.style.left = `${Math.max(8, Math.min(innerWidth - pw - 8, r.left))}px`;
  const below = r.bottom + 6, h = pop.offsetHeight;
  pop.style.top = `${below + h > innerHeight - 8 ? Math.max(8, r.top - h - 6) : below}px`;
  search.focus();

  setTimeout(() => {
    document.addEventListener('pointerdown', outside, true);
    document.addEventListener('keydown', esc, true);
  });
}
function outside(e) { if (pop && !pop.contains(e.target)) closeEmojiPicker(); }
function esc(e) { if (e.key === 'Escape') { e.stopPropagation(); closeEmojiPicker(); } }
export function closeEmojiPicker() {
  pop?.remove(); pop = null;
  document.removeEventListener('pointerdown', outside, true);
  document.removeEventListener('keydown', esc, true);
}
