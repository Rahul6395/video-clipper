// Live preview on a <canvas>, using the same maths as the ffmpeg command:
//   source -> hide areas -> reframe -> shapes / images / emoji -> frame -> logo -> text
// Shared numbers (sizes, margins, blur radius…) come from /api/config (constants.json).

import { api } from './api.js';
import { emojiUrl } from './emoji.js';
import { LAYOUT_DATA, dividerYs, fitRect, overlaps, regionOf, regionPx, slotRects } from './layouts.js';
import { CFG } from './project.js';
import { drawCaptions } from './captions-view.js';
import { drawTexts } from './text.js';

/* ---------------- images by asset id (logo, frame, image layers) ---------------- */
const images = new Map();
export function assetImage(assetId) {
  if (!assetId) return null;
  let img = images.get(assetId);
  if (!img) { img = new Image(); img.src = api.assetUrl(assetId); images.set(assetId, img); }
  return img.complete && img.naturalWidth ? img : null;
}
/** Emoji sticker images (the same 320 px PNGs the server uses). */
const emojiImgs = new Map();
function emojiImage(id) {
  let img = emojiImgs.get(id);
  if (!img) { img = new Image(); img.src = emojiUrl(id); emojiImgs.set(id, img); }
  return img.complete && img.naturalWidth ? img : null;
}

/** Overlay images (the same files the server uses). */
const overlayImgs = new Map();
function overlayImage(file) {
  let img = overlayImgs.get(file);
  if (!img) { img = new Image(); img.src = `/overlays/${file}`; overlayImgs.set(file, img); }
  return img.complete && img.naturalWidth ? img : null;
}

/*
 * Animated overlays (APNG): decode every frame once with ImageDecoder (Chrome / Edge), then show the
 * frame for the moment in the clip – the same frame the export shows, because the server also starts
 * the loop when the layer appears. Browsers without ImageDecoder show the first frame.
 */
const anims = new Map();   // file -> {frames: [{bmp, until}], total} | 'loading' | 'none'
function animFrame(file, msSinceStart) {
  const a = anims.get(file);
  if (a === undefined) { anims.set(file, 'loading'); decodeAnim(file); return null; }
  if (a === 'loading' || a === 'none') return null;
  const t = ((msSinceStart % a.total) + a.total) % a.total;
  return (a.frames.find((f) => t < f.until) || a.frames[a.frames.length - 1]).bmp;
}
async function decodeAnim(file) {
  try {
    if (!('ImageDecoder' in window)) throw new Error('no ImageDecoder');
    const data = await fetch(`/overlays/${file}`).then((r) => r.arrayBuffer());
    const dec = new ImageDecoder({ data, type: 'image/png' });
    await dec.tracks.ready;
    const n = dec.tracks.selectedTrack.frameCount, frames = [];
    let total = 0;
    for (let i = 0; i < n; i++) {
      const { image } = await dec.decode({ frameIndex: i });
      total += (image.duration || 100000) / 1000;          // microseconds -> ms
      frames.push({ bmp: await createImageBitmap(image), until: total });
      image.close();
    }
    anims.set(file, { frames, total });
  } catch { anims.set(file, 'none'); }
}

/** Use an already-loaded local image for an asset (no second download). */
export function primeAsset(assetId, img) { images.set(assetId, img); }

/* ---------------- sizes ---------------- */
const even = (n) => { n = Math.round(n); return n - (n % 2); };

/** Output size in pixels (full quality), like core.full_output_size(). */
export function outSize(format, srcW, srcH) {
  const f = CFG.formats[format];
  return f.size ? f.size : [even(srcW || 1280), even(srcH || 720)];
}

/** Is a layer shown at source time t? (ignoreEye: only look at the time range) */
export function activeAt(l, t, ignoreEye) {
  return (ignoreEye || l.visible) && (l.from == null || t >= l.from) && (l.to == null || t <= l.to);
}

/* ---------------- hide areas, on an offscreen copy of the source (max 960 px wide) ---------------- */
const off = document.createElement('canvas'), octx = off.getContext('2d');
const tmp = document.createElement('canvas'), tctx = tmp.getContext('2d');
const tiny = document.createElement('canvas'), nctx = tiny.getContext('2d');

function sourceWithHides(src, vw, vh, layers, t) {
  const hides = layers.filter((l) => l.type === 'hide' && activeAt(l, t));
  if (!hides.length) return src;
  const M = CFG.maths, k = Math.min(1, M.preview_hide_max_width / vw);
  const ow = Math.round(vw * k), oh = Math.round(vh * k);
  if (off.width !== ow || off.height !== oh) { off.width = tmp.width = ow; off.height = tmp.height = oh; }
  octx.drawImage(src, 0, 0, ow, oh);
  for (const l of hides) {
    // the same box as the server (source pixels, even numbers), scaled to this canvas
    const sw = Math.max(2, even(l.w * vw)), sh = Math.max(2, even(l.h * vh));
    const x = even(l.x * vw) * k, y = even(l.y * vh) * k, w = sw * k, h = sh * k;
    if (l.effect === 'solid') {
      octx.globalAlpha = l.opacity; octx.fillStyle = l.fill; octx.fillRect(x, y, w, h); octx.globalAlpha = 1;
    } else if (l.effect === 'pixelate') {
      // shrink to ~1/16 of the source size, grow back without smoothing (= flags=neighbor)
      tiny.width = Math.max(1, Math.floor(sw / M.pixelate_block_div));
      tiny.height = Math.max(1, Math.floor(sh / M.pixelate_block_div));
      nctx.imageSmoothingEnabled = false;
      nctx.drawImage(off, x, y, w, h, 0, 0, tiny.width, tiny.height);
      octx.imageSmoothingEnabled = false;
      octx.drawImage(tiny, 0, 0, tiny.width, tiny.height, x, y, w, h);
      octx.imageSmoothingEnabled = true;
    } else {
      // blur: the server's boxblur radius r (power 2) looks like a gaussian blur of ~0.8 r.
      // "remove" (delogo) can't run in the browser, so it is shown as a strong blur.
      const r = Math.min(Math.floor(Math.min(sw, sh) / 4), M.hide_blur_max_radius);
      const sigma = l.effect === 'blur' ? 0.8 * r * k : Math.max(6, Math.min(w, h) / 3);
      tctx.drawImage(off, 0, 0);
      octx.save(); octx.beginPath(); octx.rect(x, y, w, h); octx.clip();
      octx.filter = `blur(${sigma.toFixed(1)}px)`; octx.drawImage(tmp, 0, 0); octx.restore();
    }
  }
  return off;
}

/* ---------------- shapes + images, the same pixel geometry as the server (Pillow) ---------------- */
function drawTopLayers(ctx, cw, W, H, layers, t, clipStart = 0) {
  const s = cw / W;   // export pixels -> preview pixels
  for (const l of layers) {
    if (l.type === 'hide' || !activeAt(l, t)) continue;
    // server: x = round(fx * W), w = max(1, round(fw * W))
    const px = Math.round(l.x * W) * s, py = Math.round(l.y * H) * s;
    const pw = Math.max(1, Math.round(l.w * W)), ph = Math.max(1, Math.round(l.h * H));
    if (l.type === 'image' || l.type === 'emoji' || l.type === 'overlay') {   // stretched to the box, like the server
      let img = l.type === 'emoji' ? emojiImage(l.emoji) : l.type === 'overlay' ? overlayImage(l.file) : assetImage(l.asset_id);
      if (l.animated) {   // loop starts when the layer appears (its "from", or the clip start)
        img = animFrame(l.file, (t - Math.max(l.from ?? clipStart, clipStart)) * 1000) || img;
      }
      if (!img) continue;
      ctx.globalAlpha = l.opacity; ctx.drawImage(img, px, py, pw * s, ph * s); ctx.globalAlpha = 1;
      continue;
    }
    // border is INSIDE the box and fully opaque; corner radius = radius * half the shorter side
    const bw = l.borderOn ? Math.min(l.border_width, Math.floor(Math.min(pw, ph) / 2)) : 0;
    const r = l.radius * Math.min(pw, ph) / 2;
    const path = (inset) => {
      const x = px + inset * s, y = py + inset * s, w = (pw - 2 * inset) * s, h = (ph - 2 * inset) * s;
      ctx.beginPath();
      if (l.shape === 'ellipse') ctx.ellipse(x + w / 2, y + h / 2, Math.max(0, w / 2), Math.max(0, h / 2), 0, 0, Math.PI * 2);
      else if (l.shape === 'rounded') roundRect(ctx, x, y, w, h, Math.max(0, r - inset) * s);
      else ctx.rect(x, y, w, h);
    };
    ctx.globalAlpha = l.opacity; ctx.fillStyle = l.fill; path(0); ctx.fill(); ctx.globalAlpha = 1;
    if (bw > 0) { ctx.lineWidth = bw * s; ctx.strokeStyle = l.border; path(bw / 2); ctx.stroke(); }
  }
}
function roundRect(ctx, x, y, w, h, r) {
  r = Math.min(r, w / 2, h / 2);
  ctx.moveTo(x + r, y); ctx.arcTo(x + w, y, x + w, y + h, r); ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r); ctx.arcTo(x, y, x + w, y, r); ctx.closePath();
}

/* ---------------- layouts: slots filled with regions of the source (same as layout.py) ---------------- */
const pa = document.createElement('canvas'), pactx = pa.getContext('2d');
const pb = document.createElement('canvas'), pbctx = pb.getContext('2d');

/**
 * A blurred copy of one part of the picture (sx, sy, sw, sh in img pixels) at dw x dh, blurred by
 * sigma px. Like ffmpeg (crop, then boxblur) the edges don't fade: the patch is first drawn on a
 * stretched copy of itself, so the blur finds picture (not transparency) outside the edges.
 * Returns [canvas, pad]: the patch is at (pad, pad, dw, dh) in the canvas.
 */
function blurredPatch(img, sx, sy, sw, sh, dw, dh, sigma) {
  const pad = Math.ceil(sigma * 2) + 1, w = Math.max(1, Math.round(dw)), h = Math.max(1, Math.round(dh));
  pa.width = pb.width = w + 2 * pad; pa.height = pb.height = h + 2 * pad;
  pactx.drawImage(img, sx, sy, sw, sh, 0, 0, pa.width, pa.height);
  pactx.drawImage(img, sx, sy, sw, sh, pad, pad, w, h);
  pbctx.filter = `blur(${sigma.toFixed(1)}px)`; pbctx.drawImage(pa, 0, 0); pbctx.filter = 'none';
  return [pb, pad];
}

function drawLayout(ctx, L, img, vw, vh, cw, ch, W, H, fitWhole) {
  const s = cw / W, rects = slotRects(L, W, H);
  if (!rects.length) return;
  const blurs = L.blurOverlap ? overlaps(L, rects, vw, vh) : {};    // webcam inside the game slot
  const first = rects[0];
  const covers = !first.fit && !first.pip && first.x === 0 && first.y === 0 && first.w === W && first.h === H;
  const bg = L.background || LAYOUTS_BG(L.id);
  if (!covers && bg === 'blur') {            // blurred, zoomed copy of the whole source
    ctx.save(); ctx.filter = `blur(${Math.round(cw * 0.05)}px) brightness(0.88)`;
    ctx.translate(-cw * 0.05, -ch * 0.05); ctx.scale(1.1, 1.1);
    fitWhole('cover', 0.5); ctx.restore();
  }
  // img may be the hidden-areas canvas (smaller than the video): regions are fractions, so scale them
  const iw = img.videoWidth || img.naturalWidth || img.width, ih = img.videoHeight || img.naturalHeight || img.height;
  for (const r of rects) {
    const reg = regionOf(L, r, vw, vh);
    let sx = reg.x * iw, sy = reg.y * ih, sw = reg.w * iw, sh = reg.h * ih;
    let d = { x: r.x, y: r.y, w: r.w, h: r.h };
    if (r.fit) {
      d = fitRect(reg.w * vw, reg.h * vh, r);
    } else {                                 // cover: cut the region's extra from the middle
      const want = r.w / r.h;
      if (sw / sh > want) { const nw = sh * want; sx += (sw - nw) / 2; sw = nw; } else { const nh = sw / want; sy += (sh - nh) / 2; sh = nh; }
    }
    ctx.save();
    if (r.pip) {                             // round / rounded facecam bubble
      ctx.beginPath();
      if (r.pip === 'circle') ctx.ellipse((r.x + r.w / 2) * s, (r.y + r.h / 2) * s, r.w / 2 * s, r.h / 2 * s, 0, 0, Math.PI * 2);
      else if (r.pip === 'rounded') ctx.roundRect(r.x * s, r.y * s, r.w * s, r.h * s, LAYOUT_DATA.pip_rounded_radius * Math.min(r.w, r.h) * s);
      else ctx.rect(r.x * s, r.y * s, r.w * s, r.h * s);
      ctx.clip();
    }
    ctx.drawImage(img, sx, sy, sw, sh, d.x * s, d.y * s, d.w * s, d.h * s);
    const ov = blurs[r.name];
    if (ov) {
      // the overlap in img pixels (img may be smaller than the video), then where it lands in the slot
      const g = regionPx(reg, vw, vh), ki = iw / vw, kd = (d.w * s) / sw;
      const ox = (g.x + ov.x) * ki, oy = (g.y + ov.y) * ki, ow = ov.w * ki, oh = ov.h * ki;
      // same strength as the server: boxblur radius r (power 2) at source size looks like a gaussian of ~0.8 r
      const lr = Math.min(Math.floor(Math.min(ov.w, ov.h) / 4), CFG.maths.hide_blur_max_radius);
      const [patch, pad] = blurredPatch(img, ox, oy, ow, oh, ow * kd, oh * kd, Math.max(0.5, 0.8 * lr * ki * kd));
      ctx.beginPath(); ctx.rect(d.x * s, d.y * s, d.w * s, d.h * s); ctx.clip();      // never outside the slot
      ctx.drawImage(patch, pad, pad, patch.width - 2 * pad, patch.height - 2 * pad,
                    d.x * s + (ox - sx) * kd, d.y * s + (oy - sy) * kd, ow * kd, oh * kd);
    }
    ctx.restore();
  }
  if (L.divider?.on && L.divider.width > 0) {
    ctx.fillStyle = L.divider.color;
    const lw = Math.max(1, Math.round(L.divider.width));
    for (const y of dividerYs(rects, H)) ctx.fillRect(0, (y - Math.floor(lw / 2)) * s, cw, lw * s);
  }
}
const LAYOUTS_BG = (id) => LAYOUT_DATA.layouts.find((l) => l.id === id)?.background || 'black';

/* ---------------- the whole picture ---------------- */
export class Preview {
  constructor(canvas) { this.cv = canvas; this.ctx = canvas.getContext('2d'); }

  /** Make the canvas the output shape (max 720 px on the long side, for speed). */
  resize(W, H) {
    const k = 720 / Math.max(W, H), cw = Math.round(W * k), ch = Math.round(H * k);
    if (this.cv.width !== cw || this.cv.height !== ch) { this.cv.width = cw; this.cv.height = ch; }
  }

  draw(p, src, vw, vh, t, playing = false) {
    const [W, H] = outSize(p.output.format, vw, vh);
    this.resize(W, H);
    const ctx = this.ctx, cw = this.cv.width, ch = this.cv.height;
    // no frame yet (e.g. while the video is seeking): keep the last picture instead of flashing black
    if (!src || !vw) return;
    ctx.globalAlpha = 1; ctx.fillStyle = '#000'; ctx.fillRect(0, 0, cw, ch);

    const img = sourceWithHides(src, vw, vh, p.layers, t);          // 1. hide areas on the source
    const fit = (mode, pos) => {                                     // 2. reframe
      const s = mode === 'cover' ? Math.max(cw / vw, ch / vh) : Math.min(cw / vw, ch / vh);
      const dw = vw * s, dh = vh * s;
      ctx.drawImage(img, (cw - dw) * pos, (ch - dh) * pos, dw, dh);
    };
    const { mode, crop_pos } = p.reframe;
    if (p.layout) drawLayout(ctx, p.layout, img, vw, vh, cw, ch, W, H, fit);   //    a layout (Phase 3)
    else if (p.output.format === 'original') ctx.drawImage(img, 0, 0, cw, ch);
    else if (mode === 'cover') fit('cover', crop_pos);
    else if (mode === 'fit') fit('fit', 0.5);
    else {
      ctx.save(); ctx.filter = `blur(${Math.round(cw * 0.05)}px) brightness(0.88)`;
      ctx.translate(-cw * 0.05, -ch * 0.05); ctx.scale(1.1, 1.1);   // hide the soft blur edges
      fit('cover', 0.5); ctx.restore();
      fit('fit', 0.5);
    }
    drawTopLayers(ctx, cw, W, H, p.layers, t, p.start);                       // 3. shapes + images

    const frame = p.frame && assetImage(p.frame.asset_id);            // 4. frame
    if (frame) ctx.drawImage(frame, 0, 0, cw, ch);
    const logo = p.logo && assetImage(p.logo.asset_id);               // 5. logo, always on top
    if (logo) {
      const L = p.logo, lw = cw * Math.max(CFG.maths.logo_size_min, L.size), lh = lw * logo.height / logo.width;
      const mg = cw * CFG.maths.logo_margin;
      const pos = {
        'top-left': [mg, mg], 'top-right': [cw - lw - mg, mg],
        'bottom-left': [mg, ch - lh - mg], 'bottom-right': [cw - lw - mg, ch - lh - mg],
        center: [(cw - lw) / 2, (ch - lh) / 2],
      }[L.pos];
      ctx.globalAlpha = L.opacity; ctx.drawImage(logo, pos[0], pos[1], lw, lh); ctx.globalAlpha = 1;
    }
    drawTexts(ctx, p.texts || [], cw / W, W, H, t, p.start, p.end, playing);   // 6. text
    if (t >= p.start && t <= p.end) drawCaptions(ctx, p.captions, cw / W, W, H, t);  // 7. captions, on top
  }
}
