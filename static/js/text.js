// Text blocks: fonts, line wrapping, measuring and drawing.
//
// The SAME numbers are used by the server (app/render/text.py), so the preview matches the export:
//   - fonts.json: family, asc, desc, ratio (made by tools/make_fonts.py)
//   - the browser wraps the text with measureText and sends the exact lines
//   - line i is centred at  top + i * pitch + (asc + desc) * S / 2,  pitch = line_height * S
//
// A text in the project:
//   {id, name, visible, text, font, size, color, uppercase, outline_color, outline_width,
//    shadowOn, shadow_color, shadow_opacity, shadow_distance, align, letter_spacing, line_height,
//    max_width, boxOn, box_color, box_opacity, box_padding, box_radius, ax, y, from, to, anim_in, anim_out}
// ax = the anchor x (left edge / centre / right edge of the block, by `align`), y = the top. Both 0-1.

import { CFG } from './project.js';
import { r4 } from './ui.js';

export let FONTS = {};          // id -> {family, asc, desc, ratio, label, scripts, file}
export let DEFAULT_FONT = '';
let onFontLoaded = () => {};

/** Load fonts.json and register every font with the browser (FontFace). */
export async function loadFonts(onLoad) {
  onFontLoaded = onLoad;
  const data = await fetch('/fonts/fonts.json').then((r) => r.json());
  DEFAULT_FONT = data.default;
  for (const f of data.fonts) {
    FONTS[f.id] = f;
    const face = new FontFace(f.family, `url(/fonts/${f.file})`);
    document.fonts.add(face);
    face.load().then(() => { cache.clear(); onFontLoaded(); }).catch(() => {});
  }
}
export const fontsReady = () => document.fonts.ready;

// Same character ranges as app/library.py EMOJI_RE: emoji can't be burned in by libass.
export const EMOJI_RE = /[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}\u{2B00}-\u{2BFF}\u{2300}-\u{23FF}\u{FE0F}\u{200D}\u{20E3}\u{E0020}-\u{E007F}]/gu;
export const hasEmoji = (s) => { EMOJI_RE.lastIndex = 0; return EMOJI_RE.test(s); };
export const stripEmoji = (s) => s.replace(EMOJI_RE, '');
export const isDevanagari = (s) => /[ऀ-ॿ]/.test(s);

/* ---------------- layout (wrap + measure), cached ---------------- */
const mctx = document.createElement('canvas').getContext('2d');
const cache = new Map();

/**
 * Wrap and measure a text for an output W px wide (full size). Returns
 * {lines, S, pad, pitch, contentW, contentH, bw, bh}  (pixels at full size)
 */
export function layoutText(t, W) {
  const key = `${W}|${t.text}|${t.font}|${t.size}|${t.uppercase}|${t.letter_spacing}|${t.line_height}|${t.max_width}|${t.boxOn}|${t.box_padding}`;
  let L = cache.get(key);
  if (L) return L;
  const f = FONTS[t.font] || FONTS[DEFAULT_FONT];
  const S = t.size, pad = t.boxOn ? t.box_padding : 0;
  mctx.font = `${S}px "${f.family}"`;
  mctx.letterSpacing = `${t.letter_spacing}px`;
  const maxW = Math.max(S, t.max_width * W - 2 * pad);
  let raw = stripEmoji(t.text || '');
  if (t.uppercase) raw = raw.toUpperCase();
  // greedy word wrap, paragraph by paragraph ("\n" = a new line the user typed)
  const lines = [];
  for (const para of raw.split('\n')) {
    let line = '';
    for (const word of para.split(' ')) {
      const next = line ? `${line} ${word}` : word;
      if (line && mctx.measureText(next).width > maxW) { lines.push(line); line = word; } else line = next;
    }
    lines.push(line);
  }
  const keep = lines.slice(0, CFG.text.max_lines).map((l) => l.slice(0, CFG.text.max_line_chars));
  const contentW = Math.max(1, ...keep.map((l) => mctx.measureText(l).width));
  const pitch = t.line_height * S;
  const contentH = (keep.length - 1) * pitch + (f.asc + f.desc) * S;
  L = { lines: keep, S, pad, pitch, contentW, contentH, bw: contentW + 2 * pad, bh: contentH + 2 * pad, font: f };
  if (cache.size > 200) cache.clear();
  cache.set(key, L);
  return L;
}

/** The block (incl. box padding) as fractions of the output: {x, y, w, h}. */
export function textBox(t, W, H) {
  const L = layoutText(t, W), w = L.bw / W, h = L.bh / H;
  const x = t.align === 'left' ? t.ax : t.align === 'right' ? t.ax - w : t.ax - w / 2;
  return { x, y: t.y, w, h };
}

/** The text as the server wants it (RenderSpec "texts" item), or null if it is empty. */
export function textSpec(t, W, H) {
  const L = layoutText(t, W);
  if (!L.lines.some((l) => l.trim())) return null;
  const b = textBox(t, W, H);
  return {
    type: 'text', lines: L.lines, font: t.font, size: +t.size.toFixed(2), color: t.color,
    outline_color: t.outline_color, outline_width: +(+t.outline_width).toFixed(2),
    shadow: t.shadowOn ? { color: t.shadow_color, opacity: r4(t.shadow_opacity), distance: +(+t.shadow_distance).toFixed(2) } : null,
    align: t.align, letter_spacing: +(+t.letter_spacing).toFixed(2), line_height: r4(t.line_height),
    box: t.boxOn ? { color: t.box_color, opacity: r4(t.box_opacity), padding: +(+t.box_padding).toFixed(2), radius: r4(t.box_radius) } : null,
    x: r4(b.x), y: r4(b.y), w: r4(b.w), h: r4(b.h),
    from: t.from == null ? null : +(+t.from).toFixed(3), to: t.to == null ? null : +(+t.to).toFixed(3),
    anim_in: t.anim_in, anim_out: t.anim_out,
  };
}

/* ---------------- animation state at a moment (same as the ASS tags) ---------------- */
// returns {alpha, scale, dy (fraction of H), boxAlpha} or null when the text is hidden
function animState(t, time, clipStart, clipEnd) {
  const a = Math.max(t.from ?? clipStart, clipStart), b = Math.min(t.to ?? clipEnd, clipEnd);
  if (time < a || time > b) return null;
  const n = (t.anim_in !== 'none') + (t.anim_out !== 'none');
  const d = n ? Math.min(CFG.text.anim_seconds, (b - a) / (n + 1)) : 0;
  const st = { alpha: 1, scale: 1, dy: 0, boxAlpha: 1 };
  const big = CFG.text.pop_overshoot, dist = CFG.text.slide_distance;
  if (t.anim_in !== 'none' && time < a + d) {
    const u = (time - a) / d;
    st.boxAlpha = u;
    if (t.anim_in === 'fade') st.alpha = u;
    else if (t.anim_in === 'pop') st.scale = u < 0.7 ? big * u / 0.7 : big + (1 - big) * (u - 0.7) / 0.3;
    else { st.alpha = u; st.dy = dist * (1 - u); }
  } else if (t.anim_out !== 'none' && time > b - d) {
    const v = (b - time) / d;
    st.boxAlpha = v;
    if (t.anim_out === 'fade') st.alpha = v;
    else if (t.anim_out === 'pop') st.scale = v;
    else { st.alpha = v; st.dy = -dist * (1 - v); }
  }
  return st;
}

/* ---------------- drawing on the preview canvas ---------------- */
/**
 * Draw all visible texts. s = canvas px per output px, W/H = full output size, time = source time.
 * animate = false (video paused, the user is editing): show the finished text, not a half-popped one.
 */
export function drawTexts(ctx, texts, s, W, H, time, clipStart, clipEnd, animate = true) {
  for (const t of texts) {
    if (!t.visible) continue;
    let st = animState(t, time, clipStart, clipEnd);
    if (!st) continue;
    if (!animate) st = { alpha: 1, scale: 1, dy: 0, boxAlpha: 1 };
    const L = layoutText(t, W), f = L.font, S = L.S;
    if (!L.lines.some((l) => l.trim())) continue;
    const b = textBox(t, W, H), bx = b.x * W, by = b.y * H;

    // background box (fades with the text, like the server)
    if (t.boxOn) {
      ctx.save();
      ctx.globalAlpha = t.box_opacity * st.boxAlpha; ctx.fillStyle = t.box_color;
      const r = t.box_radius * Math.min(L.bw, L.bh) / 2;
      ctx.beginPath(); ctx.roundRect(bx * s, by * s, L.bw * s, L.bh * s, r * s); ctx.fill();
      ctx.restore();
    }

    const ax = t.align === 'left' ? bx + L.pad : t.align === 'right' ? bx + L.bw - L.pad : bx + L.bw / 2;
    ctx.save();
    ctx.font = `${S * s}px "${f.family}"`;
    ctx.letterSpacing = `${t.letter_spacing * s}px`;
    ctx.textAlign = t.align; ctx.textBaseline = 'alphabetic'; ctx.lineJoin = 'round';
    L.lines.forEach((line, i) => {
      if (!line.trim()) return;
      const cy = by + L.pad + i * L.pitch + (f.asc + f.desc) * S / 2 + st.dy * H;   // line centre
      const base = cy - (f.asc + f.desc) * S / 2 + f.asc * S;                         // its baseline
      ctx.save();
      // pop scales around the line's anchor point (like \an4/5/6 in libass)
      ctx.translate(ax * s, cy * s); ctx.scale(st.scale, st.scale); ctx.translate(-ax * s, -cy * s);
      const pass = (dx, color, alpha, withFill) => {
        ctx.globalAlpha = alpha;
        if (t.outline_width > 0) {
          ctx.lineWidth = 2 * t.outline_width * s; ctx.strokeStyle = color;
          ctx.strokeText(line, (ax + dx) * s, (base + dx) * s);
        }
        if (withFill) { ctx.fillStyle = withFill; ctx.fillText(line, (ax + dx) * s, (base + dx) * s); }
      };
      if (t.shadowOn && t.shadow_distance > 0) pass(t.shadow_distance, t.shadow_color, t.shadow_opacity * st.alpha, t.shadow_color);
      pass(0, t.outline_color, st.alpha, null);
      ctx.globalAlpha = st.alpha; ctx.fillStyle = t.color; ctx.fillText(line, ax * s, base * s);
      ctx.restore();
    });
    ctx.restore();
  }
}
