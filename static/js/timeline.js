// Zoomable timeline for choosing start / end, with a strip of thumbnails from the server.
//
//   wheel            -> zoom around the mouse        Shift+wheel / drag empty area -> scroll
//   drag a handle    -> move start or end            drag inside the clip -> move the whole clip
//   click            -> move the playhead            overview bar below -> drag to scroll
// All times snap to 0.1 s, so a 2-hour video can still be trimmed exactly.

import { clamp, fmtTime } from './ui.js';

const RULER_H = 20, STRIP_Y = 24, HANDLE_W = 10;
const MIN_SPAN = 2;            // seconds: the most zoomed-in view
const TICKS = [0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600];
const snap = (t) => Math.round(t * 10) / 10;

export class Timeline {
  /**
   * opts: getDuration(), getRange() -> [start, end], setRange(start, end, gestureKey),
   *       getTime(), seek(t), thumbUrl(t) or null, getAspect()
   */
  constructor(root, opts) {
    this.o = opts;
    this.cv = root.querySelector('canvas.main');
    this.ov = root.querySelector('canvas.over');
    this.ctx = this.cv.getContext('2d');
    this.octx = this.ov.getContext('2d');
    this.view = { start: 0, end: 1 };
    this.thumbs = new Map();     // url -> {img, state}
    this.queue = [];
    this.loading = 0;
    this.hover = null;
    this.dirty = true;
    this._bind();
    new ResizeObserver(() => { this.dirty = true; }).observe(root);
  }

  /* ---------------- view (zoom + scroll) ---------------- */
  get dur() { return Math.max(0.1, this.o.getDuration() || 0.1); }
  fit() { this.view = { start: 0, end: this.dur }; this.dirty = true; }
  zoomToClip() {
    const [a, b] = this.o.getRange(), pad = Math.max(0.5, (b - a) * 0.15);
    this.setView(a - pad, b + pad);
  }
  setView(start, end) {
    const d = this.dur;
    let span = clamp(end - start, Math.min(MIN_SPAN, d), d);
    start = clamp(start, 0, d - span);
    this.view = { start, end: start + span };
    this.dirty = true;
  }
  zoom(factor, atTime) {
    const { start, end } = this.view, span = end - start;
    const t = atTime ?? (start + end) / 2, k = (t - start) / span;
    const ns = span * factor;
    this.setView(t - k * ns, t - k * ns + ns);
  }
  pxPerSec() { return this.cv.clientWidth / (this.view.end - this.view.start); }
  x(t) { return (t - this.view.start) * this.pxPerSec(); }
  t(x) { return this.view.start + x / this.pxPerSec(); }

  /* ---------------- mouse ---------------- */
  _bind() {
    const cv = this.cv;
    cv.addEventListener('wheel', (e) => {
      e.preventDefault();
      const rect = cv.getBoundingClientRect(), mx = e.clientX - rect.left;
      if (e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
        const d = (e.shiftKey ? e.deltaY : e.deltaX) / this.pxPerSec();
        this.setView(this.view.start + d, this.view.end + d);
      } else {
        this.zoom(Math.exp(e.deltaY * 0.0015), this.t(mx));
      }
    }, { passive: false });

    cv.addEventListener('pointerdown', (e) => {
      if (e.button !== 0) return;
      const rect = cv.getBoundingClientRect(), mx = e.clientX - rect.left;
      const [a, b] = this.o.getRange();
      const xa = this.x(a), xb = this.x(b);
      let mode = 'pan';
      if (Math.abs(mx - xa) <= HANDLE_W) mode = 'start';
      else if (Math.abs(mx - xb) <= HANDLE_W) mode = 'end';
      else if (mx > xa && mx < xb) mode = 'move';
      const s = { mx, a, b, view: { ...this.view }, moved: false, key: `tl:${mode}:${Date.now()}` };
      cv.setPointerCapture(e.pointerId);
      const move = (ev) => {
        const nx = ev.clientX - rect.left, dx = nx - s.mx;
        if (Math.abs(dx) > 3) s.moved = true;
        if (!s.moved) return;
        const dt = dx / (rect.width / (s.view.end - s.view.start));
        const d = this.dur;
        if (mode === 'start') this.o.setRange(snap(clamp(this.t(nx), 0, b - 0.1)), b, s.key);
        else if (mode === 'end') this.o.setRange(a, snap(clamp(this.t(nx), a + 0.1, d)), s.key);
        else if (mode === 'move') {
          const len = b - a, na = snap(clamp(a + dt, 0, d - len));
          this.o.setRange(na, +(na + len).toFixed(3), s.key);
        } else this.setView(s.view.start - dt, s.view.end - dt);
        if (mode === 'start' || mode === 'end') this.o.seek(mode === 'start' ? this.o.getRange()[0] : this.o.getRange()[1]);
        this.dirty = true;
      };
      const up = (ev) => {
        cv.removeEventListener('pointermove', move); cv.removeEventListener('pointerup', up);
        if (!s.moved) this.o.seek(snap(clamp(this.t(ev.clientX - rect.left), 0, this.dur)));
      };
      cv.addEventListener('pointermove', move); cv.addEventListener('pointerup', up);
    });

    cv.addEventListener('pointermove', (e) => {   // cursor shape only
      const mx = e.clientX - cv.getBoundingClientRect().left;
      const [a, b] = this.o.getRange();
      const near = Math.abs(mx - this.x(a)) <= HANDLE_W || Math.abs(mx - this.x(b)) <= HANDLE_W;
      cv.style.cursor = near ? 'ew-resize' : mx > this.x(a) && mx < this.x(b) ? 'grab' : 'pointer';
      this.hover = this.t(mx); this.dirty = true;
    });
    cv.addEventListener('pointerleave', () => { this.hover = null; this.dirty = true; });

    // overview bar: the whole video; drag the window to scroll
    this.ov.addEventListener('pointerdown', (e) => {
      const rect = this.ov.getBoundingClientRect();
      const toT = (cx) => (cx - rect.left) / rect.width * this.dur;
      const span = this.view.end - this.view.start;
      const go = (cx) => this.setView(toT(cx) - span / 2, toT(cx) + span / 2);
      go(e.clientX);
      this.ov.setPointerCapture(e.pointerId);
      const move = (ev) => go(ev.clientX);
      const up = () => { this.ov.removeEventListener('pointermove', move); this.ov.removeEventListener('pointerup', up); };
      this.ov.addEventListener('pointermove', move); this.ov.addEventListener('pointerup', up);
    });
  }

  /* ---------------- thumbnails (lazy, cached, max 4 at a time) ---------------- */
  _thumb(url) {
    let th = this.thumbs.get(url);
    if (!th) { th = { img: null, state: 'new' }; this.thumbs.set(url, th); }
    if (th.state === 'new' && !this.queue.includes(url)) this.queue.push(url);
    return th;
  }
  _pump() {
    while (this.loading < 4 && this.queue.length) {
      const url = this.queue.shift(), th = this.thumbs.get(url);
      if (!th || th.state !== 'new') continue;
      th.state = 'loading'; this.loading++;
      const img = new Image();
      img.onload = () => { th.img = img; th.state = 'ok'; this.loading--; this.dirty = true; this._pump(); };
      img.onerror = () => { th.state = 'err'; this.loading--; this._pump(); };
      img.src = url;
    }
  }

  /* ---------------- drawing (called every frame; only redraws when something changed) ---------------- */
  draw() {
    const time = this.o.getTime(), [a, b] = this.o.getRange();
    const sig = `${time.toFixed(2)}|${a}|${b}|${this.dur}`;
    if (!this.dirty && sig === this._sig) return;
    this._sig = sig; this.dirty = false;

    const dpr = window.devicePixelRatio || 1, W = this.cv.clientWidth, H = this.cv.clientHeight;
    if (!W) return;
    for (const [c, w, h] of [[this.cv, W, H], [this.ov, this.ov.clientWidth, this.ov.clientHeight]]) {
      if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) { c.width = Math.round(w * dpr); c.height = Math.round(h * dpr); }
    }
    if (this.view.end > this.dur) this.setView(this.view.start, this.dur);
    const g = this.ctx;
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, W, H);
    const pps = this.pxPerSec();

    // ruler with nice tick steps
    const major = TICKS.find((s) => s * pps >= 80) || 3600;
    const minor = TICKS.filter((s) => s < major && s * pps >= 10).pop() || major;
    g.fillStyle = '#9aa3b2'; g.strokeStyle = '#3a4150'; g.font = '11px system-ui'; g.textBaseline = 'top';
    g.beginPath();
    for (let t = Math.ceil(this.view.start / minor) * minor; t <= this.view.end; t += minor) {
      const x = Math.round(this.x(t)) + 0.5, isMajor = Math.abs(t / major - Math.round(t / major)) < 1e-6;
      g.moveTo(x, isMajor ? 10 : 15); g.lineTo(x, RULER_H);
      if (isMajor) g.fillText(fmtTime(t, major < 1), x + 3, 2);
    }
    g.stroke();

    // thumbnail strip
    const sh = H - STRIP_Y, aspect = this.o.getAspect() || 16 / 9, tw = sh * aspect;
    const step = Math.max(0.25, 2 ** Math.ceil(Math.log2(tw / pps)));   // seconds per tile, a power of 2 -> cache friendly
    g.fillStyle = '#151820'; g.fillRect(0, STRIP_Y, W, sh);
    if (this.o.thumbUrl) {
      this.queue = [];   // only what is visible now
      for (let k = Math.floor(this.view.start / step); k * step < this.view.end; k++) {
        const t0 = k * step, url = this.o.thumbUrl(Math.min(t0 + step / 2, this.dur - 0.05));
        const th = this._thumb(url), x0 = this.x(t0), wpx = step * pps;
        if (th.img) {
          // "cover" crop so the picture is never stretched
          const iw = th.img.naturalWidth, ih = th.img.naturalHeight, boxA = wpx / sh;
          let sx = 0, sy = 0, sw = iw, shh = ih;
          if (iw / ih > boxA) { sw = ih * boxA; sx = (iw - sw) / 2; } else { shh = iw / boxA; sy = (ih - shh) / 2; }
          g.drawImage(th.img, sx, sy, sw, shh, x0, STRIP_Y, wpx + 0.5, sh);
        }
        g.fillStyle = '#0d0f13'; g.fillRect(Math.round(x0), STRIP_Y, 1, sh);
      }
      this._pump();
    } else {
      g.fillStyle = '#6b7383'; g.textBaseline = 'middle';
      g.fillText('Thumbnails appear when the upload is finished', 10, STRIP_Y + sh / 2);
    }

    // dim everything outside the clip, then the clip border + handles
    const xa = this.x(a), xb = this.x(b);
    g.fillStyle = '#000000a0';
    g.fillRect(0, STRIP_Y, Math.max(0, xa), sh); g.fillRect(xb, STRIP_Y, Math.max(0, W - xb), sh);
    g.strokeStyle = '#ff3d6e'; g.lineWidth = 2; g.strokeRect(xa, STRIP_Y + 1, xb - xa, sh - 2);
    g.fillStyle = '#ff3d6e33'; g.fillRect(xa, RULER_H - 2, xb - xa, 4);
    for (const xh of [xa, xb]) {
      g.fillStyle = '#ff3d6e'; g.beginPath(); g.roundRect?.(xh - HANDLE_W / 2, STRIP_Y, HANDLE_W, sh, 3); g.fill();
      g.fillStyle = '#fff'; g.fillRect(xh - 1, STRIP_Y + sh / 2 - 8, 2, 16);
    }

    // hover time + playhead
    if (this.hover !== null) {
      const xh = this.x(this.hover);
      g.fillStyle = '#ffffff40'; g.fillRect(Math.round(xh), STRIP_Y, 1, sh);
    }
    const xp = this.x(time);
    if (xp >= 0 && xp <= W) {
      g.fillStyle = '#fff'; g.fillRect(Math.round(xp) - 1, 6, 2, H - 6);
      g.beginPath(); g.moveTo(xp - 6, 0); g.lineTo(xp + 6, 0); g.lineTo(xp, 8); g.fill();
    }

    // overview bar
    const o = this.octx, OW = this.ov.clientWidth, OH = this.ov.clientHeight, d = this.dur;
    o.setTransform(dpr, 0, 0, dpr, 0, 0); o.clearRect(0, 0, OW, OH);
    o.fillStyle = '#ff3d6e88'; o.fillRect(a / d * OW, 0, Math.max(2, (b - a) / d * OW), OH);
    o.strokeStyle = '#ffffffcc'; o.lineWidth = 1.5;
    o.strokeRect(this.view.start / d * OW + 1, 1, Math.max(4, (this.view.end - this.view.start) / d * OW - 2), OH - 2);
    o.fillStyle = '#fff'; o.fillRect(time / d * OW, 0, 1.5, OH);
  }

  zoomLabel() {
    const span = this.view.end - this.view.start;
    return span >= this.dur - 0.01 ? 'Whole video' : `Showing ${fmtTime(span)}`;
  }
}
