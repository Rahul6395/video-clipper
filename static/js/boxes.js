// Draggable / resizable boxes on top of a picture (the source video or the preview canvas).
//
// The overlay <div class="ov"> has pointer-events:none, so clicks between boxes go to what is under
// it; only the boxes catch the mouse. Boxes are placed in % of the overlay, and the overlay is placed
// exactly over the picture every frame (place()).
//
//   const b = new Boxes(ovEl, { onSelect(id), onDrag(id, dx, dy, {resize, corner, shift, gesture, first}),
//                               onWheel(id, steps), corners: true })
//   b.place(rect)                          rect = where the picture is inside the overlay's parent
//   b.sync(items, selectedId)              items = [{id, name, x, y, w, h, dim, color}]
//
// corners: true = a resize handle on all 4 corners (else only bottom-right). onDrag gets the corner
// ('nw' | 'ne' | 'sw' | 'se') in `corner`; resizeBox() below does the maths. dx / dy are fractions
// of the overlay. onWheel: steps > 0 = wheel down (smaller), < 0 = wheel up (bigger).

const CORNERS = ['nw', 'ne', 'sw', 'se'];
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

/**
 * Resize a box {x, y, w, h} (fractions 0-1) by dragging one corner by (dx, dy); the opposite corner
 * stays where it is. ratio = w/h to keep (null = any shape). The box stays inside 0-1 and is at
 * least `min` wide and high. Also used to draw a new box: start with w = h = 0 at the mouse-down point.
 */
export function resizeBox(s, corner, dx, dy, ratio = null, min = 0.02) {
  const east = corner.includes('e'), south = corner.includes('s');
  const ax = east ? s.x : s.x + s.w, ay = south ? s.y : s.y + s.h;          // the corner that stays
  const maxW = east ? 1 - ax : ax, maxH = south ? 1 - ay : ay;              // room up to the edges
  let w = s.w + (east ? dx : -dx), h = s.h + (south ? dy : -dy);
  if (ratio) {                         // keep the shape: follow the mouse on the side that moved most
    const minW = Math.max(min, min * ratio), wy = h * ratio;
    w = Math.abs(wy - s.w) > Math.abs(w - s.w) ? wy : w;
    w = clamp(w, minW, Math.min(maxW, maxH * ratio));
    h = w / ratio;
  } else {
    w = clamp(w, min, maxW); h = clamp(h, min, maxH);
  }
  w = Math.min(w, maxW); h = Math.min(h, maxH);
  return { x: east ? ax : ax - w, y: south ? ay : ay - h, w, h };
}

export class Boxes {
  constructor(ov, { onSelect, onDrag, onDragEnd, onWheel, corners = false }) {
    this.ov = ov; this.onSelect = onSelect; this.onDrag = onDrag; this.onDragEnd = onDragEnd;
    this.onWheel = onWheel; this.corners = corners;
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
        el.dataset.id = it.id;
        el.innerHTML = '<span class="tag"></span>' + (this.corners
          ? CORNERS.map((c) => `<div class="rs ${c}" data-corner="${c}" title="Drag to resize"></div>`).join('')
          : '<div class="rs se" data-corner="se" title="Resize"></div>');
        el.addEventListener('pointerdown', (e) => this._down(e, it.id, el));
        if (this.onWheel) {
          el.addEventListener('wheel', (e) => {
            e.preventDefault(); e.stopPropagation();
            this.onSelect(it.id);
            this.onWheel(it.id, Math.sign(e.deltaY));
          }, { passive: false });
        }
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
    const corner = e.target.dataset?.corner || null;
    const resize = !!corner;
    const r = this.ov.getBoundingClientRect();
    const start = { px: e.clientX, py: e.clientY };
    el.setPointerCapture(e.pointerId);   // keep getting moves even outside the box
    const gesture = `box:${id}:${Date.now()}`;
    const move = (ev) => this.onDrag(id, (ev.clientX - start.px) / r.width, (ev.clientY - start.py) / r.height,
                                     { resize, corner, shift: ev.shiftKey, gesture, first: false });
    const up = () => {
      el.removeEventListener('pointermove', move); el.removeEventListener('pointerup', up); el.removeEventListener('pointercancel', up);
      this.onDragEnd?.(id);
    };
    this.onDrag(id, 0, 0, { resize, corner, shift: e.shiftKey, gesture, first: true });
    el.addEventListener('pointermove', move); el.addEventListener('pointerup', up); el.addEventListener('pointercancel', up);
  }
}
