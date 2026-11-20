// Draggable / resizable boxes on top of a picture (the source video or the preview canvas).
//
// The overlay <div class="ov"> has pointer-events:none, so the video controls under it still
// work; only the boxes catch the mouse. Boxes are placed in % of the overlay, and the overlay
// is placed exactly over the picture every frame (place()).
//
//   const b = new Boxes(ovEl, { onSelect(id), onDrag(id, start, dx, dy, {resize, shift}) })
//   b.place(rect)                          rect = where the picture is inside the overlay's parent
//   b.sync(items, selectedId)              items = [{id, name, x, y, w, h, dim, color}]

export class Boxes {
  constructor(ov, { onSelect, onDrag, onDragEnd }) {
    this.ov = ov; this.onSelect = onSelect; this.onDrag = onDrag; this.onDragEnd = onDragEnd;
    this.els = new Map();
    this._css = '';
  }

  place(r) {
    const css = r ? `left:${r.x}px;top:${r.y}px;width:${r.w}px;height:${r.h}px` : 'display:none';
    if (css !== this._css) { this.ov.style.cssText = css; this._css = css; }
  }

  sync(items, selectedId) {
    const keep = new Set();
    for (const it of items) {
      keep.add(it.id);
      let el = this.els.get(it.id);
      if (!el) {
        el = document.createElement('div');
        el.className = 'lbox';
        el.innerHTML = '<span class="tag"></span><div class="rs" title="Resize"></div>';
        el.addEventListener('pointerdown', (e) => this._down(e, it.id, el));
        this.ov.appendChild(el);
        this.els.set(it.id, el);
      }
      const tag = el.firstChild;
      if (tag.textContent !== it.name) tag.textContent = it.name;
      el.classList.toggle('sel', it.id === selectedId);
      if (it.color && el._color !== it.color) {        // layout region boxes have their slot colour
        el._color = it.color;
        el.style.borderColor = it.color; tag.style.background = it.color; tag.style.color = '#000';
        el.classList.add('region');
      }
      el.classList.toggle('off', !!it.dim);
      el.style.left = it.x * 100 + '%'; el.style.top = it.y * 100 + '%';
      el.style.width = it.w * 100 + '%'; el.style.height = it.h * 100 + '%';
    }
    for (const [id, el] of this.els) if (!keep.has(id)) { el.remove(); this.els.delete(id); }
  }

  _down(e, id, el) {
    if (e.button !== 0) return;
    e.preventDefault(); e.stopPropagation();
    this.onSelect(id);
    const resize = e.target.classList.contains('rs');
    const r = this.ov.getBoundingClientRect();
    const start = { px: e.clientX, py: e.clientY };
    el.setPointerCapture(e.pointerId);   // keep getting moves even outside the box
    const gesture = `box:${id}:${Date.now()}`;
    const move = (ev) => this.onDrag(id, (ev.clientX - start.px) / r.width, (ev.clientY - start.py) / r.height,
                                     { resize, shift: ev.shiftKey, gesture, first: false });
    const up = () => {
      el.removeEventListener('pointermove', move); el.removeEventListener('pointerup', up); el.removeEventListener('pointercancel', up);
      this.onDragEnd?.(id);
    };
    this.onDrag(id, 0, 0, { resize, shift: e.shiftKey, gesture, first: true });
    el.addEventListener('pointermove', move); el.addEventListener('pointerup', up); el.addEventListener('pointercancel', up);
  }
}
