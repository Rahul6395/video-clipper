// Layouts in the browser: the same file (/api/layouts = app/render/layouts.json) and the same
// maths as app/render/layout.py, so the preview shows exactly what the export will be.
//
// project.layout = {id, split, regions: {slot: {x, y, w, h}}, divider: {on, color, width},
//                   background, pip: {corner, size, shape}, swap, blurOverlap, fit}
// split = the FACECAM band height. swap = the bands upside down (sizes stay the same).
// fit = "Fit band to webcam": the split follows the FACECAM box's shape (see fitSplit).
// The FACECAM box can be any shape (it is cover-cropped into its slot); other cover slots are locked
// to their slot's shape. Old projects have no "fit" -> off, and their locked boxes render the same.
// A region is a box on the SOURCE (fractions 0-1). Missing region = a centred cover crop.

export let LAYOUT_DATA = null;
export const LAYOUTS = {};

export async function loadLayouts() {
  LAYOUT_DATA = await fetch('/api/layouts').then((r) => r.json());
  for (const l of LAYOUT_DATA.layouts) LAYOUTS[l.id] = l;
}

const even = (n) => { n = Math.round(n); return n - (n % 2); };
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const val = (v, S) => (typeof v === 'number' ? v : v === 'S' ? S : 1 - S);

export function splitOf(lay, split) {
  const sp = lay.split;
  return sp ? clamp(split ?? sp.default, sp.min, sp.max) : 0;
}
function pipOf(lay, L) {
  const p = lay.pip;
  return { corner: L.pip?.corner || p.corner, size: clamp(L.pip?.size || p.size, p.size_min, p.size_max), shape: L.pip?.shape || p.shape };
}

/** Every slot in OUTPUT pixels: {name, kind, x, y, w, h, fit, pip}. Same as slot_rects() in Python. */
export function slotRects(L, W, H) {
  const lay = LAYOUTS[L.id]; if (!lay) return [];
  const S = splitOf(lay, L.split);
  return lay.slots.map((s) => {
    if (s.pip) {
      const p = pipOf(lay, L);
      const pw = Math.max(2, even(p.size * W)), ph = Math.max(2, even(pw / LAYOUT_DATA.pip_aspect[p.shape]));
      const m = even(lay.pip.margin * W);
      return { name: s.name, kind: s.kind, x: p.corner.includes('left') ? m : W - pw - m,
               y: p.corner.includes('top') ? m : H - ph - m, w: pw, h: ph, fit: false, pip: p.shape };
    }
    let fy0 = val(s.y, S), fy1 = val(s.y, S) + val(s.h, S);
    if (L.swap && lay.swap) [fy0, fy1] = [1 - fy1, 1 - fy0];      // upside down
    const x0 = even(val(s.x, S) * W), y0 = even(fy0 * H);
    const x1 = Math.min(even((val(s.x, S) + val(s.w, S)) * W), W), y1 = Math.min(even(fy1 * H), H);
    return { name: s.name, kind: s.kind, x: x0, y: y0, w: Math.max(2, x1 - x0), h: Math.max(2, y1 - y0), fit: !!s.fit, pip: null };
  });
}

/** Biggest centred box of the source with the slot's shape. Fit slots: the whole source. */
export function defaultRegion(rect, iw, ih) {
  if (rect.fit) return { x: 0, y: 0, w: 1, h: 1 };
  const want = rect.w / rect.h;
  if (iw / ih > want) { const w = ih * want / iw; return { x: (1 - w) / 2, y: 0, w, h: 1 }; }
  const h = iw / want / ih;
  return { x: 0, y: (1 - h) / 2, w: 1, h };
}
export const regionOf = (L, rect, iw, ih) => L.regions?.[rect.name] || defaultRegion(rect, iw, ih);

/** The region's shape as w/h in fractions, for a slot (so it fills the slot without stretching). */
export const fracAspect = (rect, iw, ih) => (rect.w / rect.h) * ih / iw;

/** Can this slot's box have any shape? FACECAM boxes and fitted slots: yes. Others keep the slot's shape. */
export const freeShape = (rect) => rect.fit || rect.kind === 'facecam';

/**
 * The split that gives the FACECAM band the box's shape (in source pixels), clamped to the layout's
 * range – like fit_split() in Python. null = the layout has no split / no facecam band.
 * Example: a 428x260 webcam in a 1080x1920 output -> 1080 / (1.646 * 1920) = 0.342.
 */
export function fitSplit(lay, reg, iw, ih, W, H) {
  const sp = lay.split, cam = lay.slots.find((s) => s.kind === 'facecam' && !s.pip);
  if (!sp || !cam || cam.h !== 'S' || !reg) return null;
  const px = regionPx(reg, iw, ih);
  return clamp(val(cam.w, 0) * W / (px.w / px.h * H), sp.min, sp.max);
}

/** How many times bigger the box appears in the video (cover crop: the larger of the two scales). */
export function zoomOf(rect, reg, iw, ih) {
  const px = regionPx(reg, iw, ih);
  return rect.fit ? Math.min(rect.w / px.w, rect.h / px.h) : Math.max(rect.w / px.w, rect.h / px.h);
}

/**
 * Make a region the slot's shape (cover slots only), keeping its centre, staying inside the source.
 * mode 'inside': shrink the long side (used for a detected webcam: only webcam pixels).
 */
export function lockRegion(reg, rect, iw, ih) {
  if (freeShape(rect)) return reg;
  const r = fracAspect(rect, iw, ih);
  let { x, y, w, h } = reg;
  const cx = x + w / 2, cy = y + h / 2;
  if (w / h > r) w = h * r; else h = w / r;
  if (w > 1) { w = 1; h = w / r; }
  if (h > 1) { h = 1; w = h * r; }
  x = clamp(cx - w / 2, 0, 1 - w); y = clamp(cy - h / 2, 0, 1 - h);
  return { x, y, w, h };
}

/** Region in source pixels: even numbers, inside the frame – like region_px() in Python. */
export function regionPx(reg, iw, ih) {
  const x = Math.max(0, Math.min(even(reg.x * iw), even(iw - 2))), y = Math.max(0, Math.min(even(reg.y * ih), even(ih - 2)));
  return { x, y, w: Math.max(2, Math.min(even(reg.w * iw), even(iw - x))), h: Math.max(2, Math.min(even(reg.h * ih), even(ih - y))) };
}

/**
 * Where the FACECAM region shows inside a GAME region, in source pixels relative to the game region
 * (like overlap_px() in Python). null = they don't overlap (or only a few pixels).
 */
export function overlapPx(game, cam) {
  let x0 = Math.max(game.x, cam.x), y0 = Math.max(game.y, cam.y);
  const x1r = Math.min(game.x + game.w, cam.x + cam.w), y1r = Math.min(game.y + game.h, cam.y + cam.h);
  x0 = even(x0 - game.x); y0 = even(y0 - game.y);
  const x1 = Math.min(even(x1r - game.x + 1), game.w), y1 = Math.min(even(y1r - game.y + 1), game.h);
  if (x1 - x0 < 8 || y1 - y0 < 8) return null;
  return { x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
}

/** game slot name -> overlap box, for every game slot that shows the webcam. */
export function overlaps(L, rects, iw, ih) {
  const cam = rects.find((r) => r.kind === 'facecam');
  const out = {};
  if (!cam) return out;
  const c = regionPx(regionOf(L, cam, iw, ih), iw, ih);
  for (const r of rects) {
    if (r.kind !== 'game') continue;
    const ov = overlapPx(regionPx(regionOf(L, r, iw, ih), iw, ih), c);
    if (ov) out[r.name] = ov;
  }
  return out;
}

/** A W x H picture region fitted (not cropped) and centred inside a slot – like fit_rect() in Python. */
export function fitRect(cw, ch, rect) {
  const s = Math.min(rect.w / cw, rect.h / ch);
  const fw = Math.max(2, even(cw * s)), fh = Math.max(2, even(ch * s));
  return { x: rect.x + even((rect.w - fw) / 2), y: rect.y + even((rect.h - fh) / 2), w: fw, h: fh };
}

/** y positions of the lines between bands. */
export function dividerYs(rects, H) {
  const ys = new Set();
  for (const r of rects) if (!r.pip) for (const y of [r.y, r.y + r.h]) if (y > 0 && y < H) ys.add(y);
  return [...ys].sort((a, b) => a - b);
}

/** Old projects (mode + crop position) -> a layout. */
export function layoutFromReframe(reframe, iw, ih, W, H) {
  if (reframe.mode === 'blur') return { id: 'blur_back', regions: {} };
  if (reframe.mode === 'fit') return { id: 'original', regions: {} };
  const L = { id: 'full', regions: {} };
  const rect = slotRects(L, W, H)[0];
  const reg = defaultRegion(rect, iw, ih), p = reframe.crop_pos ?? 0.5;
  L.regions.game = { ...reg, x: (1 - reg.w) * p, y: (1 - reg.h) * p };
  return L;
}

export const kindColor = (kind) => LAYOUT_DATA.kinds[kind]?.color || '#ffffff';
/** "FACECAM", "GAME", "BAND 2" */
export function slotLabel(rect) {
  const base = LAYOUT_DATA.kinds[rect.kind]?.label || rect.name.toUpperCase();
  const n = rect.name.match(/\d+$/);
  return n ? `${base} ${n[0]}` : base;
}
