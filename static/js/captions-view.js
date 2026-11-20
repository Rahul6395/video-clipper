// Captions on the preview canvas + what is sent to the server. Same maths as app/render/captions.py:
// the block of lines is centred on (W/2, y*H); line i is centred at top + i*pitch + (asc+desc)*S/2.

import { applyTools, chunkAt } from './captions-core.js';
import { FONTS, stripEmoji } from './text.js';

export const PRESETS = {
  bold_pop: { label: 'Bold Pop', style: { font: 'montserrat-900', size: 76, color: '#ffffff', active_color: '#ffd400',
    outline_color: '#000000', outline_width: 7, shadowOn: true, shadow_color: '#000000', shadow_opacity: 0.6, shadow_distance: 5,
    boxOn: false, mode: 'highlight', anim: 'pop', y: 0.72, max_width: 0.86, line_height: 1.12 }, uppercase: true },
  karaoke: { label: 'Karaoke', style: { font: 'poppins-800', size: 64, color: '#ffffff', active_color: '#22d3ee',
    outline_color: '#000000', outline_width: 5, shadowOn: false, boxOn: false, mode: 'karaoke', anim: 'none',
    y: 0.74, max_width: 0.86, line_height: 1.15 }, uppercase: false },
  boxed: { label: 'Boxed', style: { font: 'poppins-700', size: 56, color: '#ffffff', active_color: '#ffd400',
    outline_color: '#000000', outline_width: 0, shadowOn: false, boxOn: true, box_color: '#000000', box_opacity: 0.75,
    box_padding: 14, mode: 'highlight', anim: 'none', y: 0.76, max_width: 0.8, line_height: 1.35 }, uppercase: false },
  minimal: { label: 'Minimal', style: { font: 'poppins-700', size: 44, color: '#ffffff', active_color: '#ffffff',
    outline_color: '#000000', outline_width: 3, shadowOn: false, boxOn: false, mode: 'plain', anim: 'none',
    y: 0.88, max_width: 0.84, line_height: 1.2 }, uppercase: false },
  hindi_bold: { label: 'Hindi Bold', style: { font: 'noto-devanagari-700', size: 70, color: '#ffffff', active_color: '#ffd400',
    outline_color: '#000000', outline_width: 6, shadowOn: true, shadow_color: '#000000', shadow_opacity: 0.6, shadow_distance: 4,
    boxOn: false, mode: 'highlight', anim: 'pop', y: 0.72, max_width: 0.86, line_height: 1.2 }, uppercase: false },
};

export function newCaptions() {
  const p = PRESETS.bold_pop;
  return {
    visible: true, words: [], language: null, model: null, chunks: [],
    settings: { by: 'words', maxWords: 3, maxChars: 18 },
    tools: { uppercase: p.uppercase, removeFillers: false, censor: '' },
    style: { preset: 'bold_pop', box_color: '#000000', box_opacity: 0.75, box_padding: 14,
             shadow_color: '#000000', shadow_opacity: 0.6, shadow_distance: 4, ...p.style },
  };
}

/* ---------------- break a chunk into lines with the real font ---------------- */
const mctx = typeof document !== 'undefined' ? document.createElement('canvas').getContext('2d') : null;
const cache = new Map();

function fontOf(st) { return FONTS[st.font] || Object.values(FONTS)[0]; }

/** Lines of words that fit in max_width (px at full output width W). */
export function chunkLines(chunk, st, W) {
  const f = fontOf(st);
  const key = `${W}|${st.font}|${st.size}|${st.max_width}|${st.boxOn ? st.box_padding : 0}|${chunk.words.map((w) => w.text).join(' ')}`;
  let lines = cache.get(key);
  if (lines) return lines;
  mctx.font = `${st.size}px "${f.family}"`;
  mctx.letterSpacing = '0px';
  const maxW = st.max_width * W - 2 * (st.boxOn ? st.box_padding : st.outline_width);
  lines = [];
  let cur = [];
  for (const w of chunk.words) {
    const next = [...cur, w];
    if (cur.length && mctx.measureText(next.map((x) => x.text).join(' ')).width > maxW) { lines.push(cur); cur = [w]; } else cur = next;
  }
  if (cur.length) lines.push(cur);
  lines = lines.slice(0, 4);
  if (cache.size > 500) cache.clear();
  cache.set(key, lines);
  return lines;
}

/** The chunks that are shown (tools applied, emoji removed). */
export function displayChunks(cap) {
  return applyTools(cap.chunks, cap.tools)
    .map((c) => ({ ...c, words: c.words.map((w) => ({ ...w, text: stripEmoji(w.text) })).filter((w) => w.text.trim()) }))
    .filter((c) => c.words.length);
}

/* ---------------- the "captions" part of the RenderSpec ---------------- */
export function captionsSpec(cap, W) {
  if (!cap?.visible || !cap.chunks.length) return null;
  const st = cap.style;
  const chunks = displayChunks(cap).map((c) => ({
    start: +c.start.toFixed(3), end: +Math.max(c.end, c.start + 0.05).toFixed(3),
    lines: chunkLines(c, st, W).map((line) => line.map((w) => ({ text: w.text.slice(0, 60), start: +w.start.toFixed(3), end: +w.end.toFixed(3) }))),
  }));
  return {
    style: {
      font: st.font, size: +(+st.size).toFixed(2), color: st.color, active_color: st.active_color,
      outline_color: st.outline_color, outline_width: +(+st.outline_width).toFixed(2),
      shadow: st.shadowOn ? { color: st.shadow_color, opacity: +(+st.shadow_opacity).toFixed(3), distance: +(+st.shadow_distance).toFixed(2) } : null,
      box: st.boxOn ? { color: st.box_color, opacity: +(+st.box_opacity).toFixed(3), padding: +(+st.box_padding).toFixed(2) } : null,
      mode: st.mode, anim: st.anim, y: +(+st.y).toFixed(4), line_height: +(+st.line_height).toFixed(3),
    },
    chunks,
  };
}

/** Where the caption block is (fractions of the output), for the drag box on the preview. */
export function captionBox(cap, W, H, t) {
  const st = cap.style, f = fontOf(st), S = st.size;
  const chunks = displayChunks(cap);
  const c = chunkAt(chunks, t) || chunks[0];
  const n = c ? chunkLines(c, st, W).length : 1;
  const h = ((n - 1) * st.line_height * S + (f.asc + f.desc) * S) / H;
  return { x: (1 - st.max_width) / 2, y: st.y - h / 2, w: st.max_width, h };
}

/* ---------------- drawing ---------------- */
function popScale(anim, ms) {
  if (anim === 'pop') return ms < 90 ? 1 + 0.18 * ms / 90 : ms < 180 ? 1.18 - 0.18 * (ms - 90) / 90 : 1;
  return 1;
}
function bounceScale(ms) {   // [sx, sy] like \t(0,80,\fscx90\fscy122)\t(80,170,\fscx106\fscy94)\t(170,240,...)
  const lerp = (a, b, k) => a + (b - a) * k;
  if (ms < 80) return [lerp(1, 0.9, ms / 80), lerp(1, 1.22, ms / 80)];
  if (ms < 170) return [lerp(0.9, 1.06, (ms - 80) / 90), lerp(1.22, 0.94, (ms - 80) / 90)];
  if (ms < 240) return [lerp(1.06, 1, (ms - 170) / 70), lerp(0.94, 1, (ms - 170) / 70)];
  return [1, 1];
}

/** Draw the caption that is on screen at source time t. s = canvas px per output px. */
export function drawCaptions(ctx, cap, s, W, H, t) {
  if (!cap?.visible || !cap.chunks.length) return;
  const chunks = displayChunks(cap);
  const c = chunkAt(chunks, t);
  if (!c) return;
  const st = cap.style, f = fontOf(st), S = st.size;
  const lines = chunkLines(c, st, W);
  const pitch = st.line_height * S, block = (lines.length - 1) * pitch + (f.asc + f.desc) * S;
  const top = st.y * H - block / 2;
  const flat = lines.flat();
  // the word being said (highlight mode): the last word that has started
  let active = -1;
  flat.forEach((w, i) => { if (t >= w.start) active = i; });

  ctx.save();
  ctx.font = `${S * s}px "${f.family}"`;
  ctx.textBaseline = 'alphabetic'; ctx.lineJoin = 'round'; ctx.letterSpacing = '0px';
  let k = 0;
  lines.forEach((line, i) => {
    const cy = top + i * pitch + (f.asc + f.desc) * S / 2;
    const base = cy - (f.asc + f.desc) * S / 2 + f.asc * S;
    const space = ctx.measureText(' ').width / s;
    const widths = line.map((w) => ctx.measureText(w.text).width / s);
    const lw = widths.reduce((a, b) => a + b, 0) + space * (line.length - 1);
    let x = W / 2 - lw / 2;
    if (st.boxOn) {   // libass BorderStyle 3: a box around the line, padding = box_padding
      ctx.globalAlpha = st.box_opacity; ctx.fillStyle = st.box_color;
      const p = st.box_padding;
      ctx.fillRect((x - p) * s, (cy - (f.asc + f.desc) * S / 2 - p) * s, (lw + 2 * p) * s, ((f.asc + f.desc) * S + 2 * p) * s);
      ctx.globalAlpha = 1;
    }
    line.forEach((w, wi) => {
      const idx = k++, ww = widths[wi];
      let color = st.color, fill = 0;
      if (st.mode === 'highlight' && idx === active) color = st.active_color;
      if (st.mode === 'karaoke') fill = Math.max(0, Math.min(1, (t - w.start) / Math.max(0.01, w.end - w.start)));
      ctx.save();
      if (st.mode === 'highlight' && idx === active && st.anim !== 'none') {
        const ms = (t - w.start) * 1000;
        const [sx, sy] = st.anim === 'bounce' ? bounceScale(ms) : [popScale(st.anim, ms), popScale(st.anim, ms)];
        const cx = (x + ww / 2) * s, cyy = cy * s;
        ctx.translate(cx, cyy); ctx.scale(sx, sy); ctx.translate(-cx, -cyy);
      }
      const draw = (dx, col, alpha, strokeOnly) => {
        ctx.globalAlpha = alpha;
        if (st.outline_width > 0 && !st.boxOn) {
          ctx.lineWidth = 2 * st.outline_width * s; ctx.strokeStyle = strokeOnly ? col : st.outline_color;
          ctx.strokeText(w.text, (x + dx) * s, (base + dx) * s);
        }
        if (!strokeOnly || st.outline_width <= 0) { ctx.fillStyle = col; ctx.fillText(w.text, (x + dx) * s, (base + dx) * s); }
      };
      if (st.shadowOn && !st.boxOn && st.shadow_distance > 0) draw(st.shadow_distance, st.shadow_color, st.shadow_opacity, false);
      draw(0, color, 1, false);
      if (fill > 0) {   // karaoke: the said part of the word in the active colour, left to right
        ctx.beginPath(); ctx.rect(x * s, (base - f.asc * S) * s, ww * fill * s, (f.asc + f.desc) * S * s); ctx.clip();
        ctx.globalAlpha = 1; ctx.fillStyle = st.active_color; ctx.fillText(w.text, x * s, base * s);
      }
      ctx.restore();
      x += ww + space;
    });
  });
  ctx.restore();
}
