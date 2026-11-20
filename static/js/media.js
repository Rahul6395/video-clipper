// The ONE source player. Normally a <video>. If the browser can't play the codec
// (e.g. HEVC, ProRes), it switches to "frames" mode: JPG frames from the server, one per seek.
//
//   media.setLocal(file)      play the user's local file (no upload needed)
//   media.setRemote(id)       play the uploaded file from the server (after a page reload)
//   media.useFrames(id, info) server frames mode
//   media.time / seek(t) / play() / pause() / paused / drawable / width / height / duration
//   media.on('meta' | 'unsupported' | 'mode' | 'play' | 'pause', fn)

import { api } from './api.js';

export class Media {
  constructor({ video, img, badge, empty }) {
    this.video = video; this.img = img; this.badge = badge; this.empty = empty;
    this.mode = 'none';
    this.handlers = {};
    this.info = null;            // {width, height, duration} we trust (server info wins)
    this.frameSource = null;     // source id for frames mode
    this._t = 0; this._playing = false; this._timer = null;
    this._wantFrame = null; this._loadingFrame = false;

    video.addEventListener('loadedmetadata', () => {
      if (!video.videoWidth) return this._unsupported('This browser can play the sound of this file but not its picture.');
      this.mode = 'video';
      this._show();
      this.emit('meta');
    });
    video.addEventListener('error', () => {
      if (this.mode === 'frames' || !video.getAttribute('src')) return;
      this._unsupported("This browser can't play this video format (codec).");
    });
    video.addEventListener('play', () => this.emit('play'));
    video.addEventListener('pause', () => this.emit('pause'));
    img.addEventListener('load', () => { this._loadingFrame = false; this._nextFrame(); });
    img.addEventListener('error', () => { this._loadingFrame = false; this._nextFrame(); });
    this._show();
  }

  on(ev, fn) { (this.handlers[ev] ||= []).push(fn); return this; }
  emit(ev, data) { (this.handlers[ev] || []).forEach((fn) => fn(data)); }

  /* ---- sources ---- */
  setLocal(file) {
    this._reset();
    this._url = URL.createObjectURL(file);
    this.video.src = this._url;
  }
  setRemote(sourceId) {
    this._reset();
    this.video.src = api.fileUrl(sourceId);
  }
  useFrames(sourceId, info) {
    this.pause();
    this.video.removeAttribute('src'); this.video.load();
    this.mode = 'frames'; this.frameSource = sourceId; this.info = info;
    this._show();
    this.seek(this._t);
    this.emit('mode', 'frames');
    this.emit('meta');
  }
  setInfo(info) { this.info = info; }
  _unsupported(reason) {
    this.mode = 'unsupported';
    this._show();
    this.emit('unsupported', reason);
  }
  _reset() {
    this.pause();
    if (this._url) URL.revokeObjectURL(this._url);
    this._url = null; this.mode = 'none'; this.frameSource = null; this._t = 0;
    this.img.removeAttribute('src');
  }
  _show() {
    const frames = this.mode === 'frames';
    this.video.classList.toggle('hidden', frames || this.mode === 'unsupported' || this.mode === 'none');
    this.img.classList.toggle('hidden', !frames);
    this.badge.classList.toggle('hidden', !frames);
    this.empty.classList.toggle('hidden', this.mode !== 'unsupported' && this.mode !== 'none');
    this.empty.textContent = this.mode === 'unsupported'
      ? 'This browser cannot show this video. Frames from the server appear when the upload is finished.'
      : 'No video yet';
  }

  /* ---- size + time ---- */
  get ready() { return this.mode === 'video' || this.mode === 'frames'; }
  get width() { return this.mode === 'video' ? this.video.videoWidth : this.info?.width || 0; }
  get height() { return this.mode === 'video' ? this.video.videoHeight : this.info?.height || 0; }
  get duration() {
    const d = this.mode === 'video' ? this.video.duration : NaN;
    return isFinite(d) && d > 0 ? d : this.info?.duration || 0;
  }
  get time() { return this.mode === 'video' ? this.video.currentTime : this._t; }
  get paused() { return this.mode === 'video' ? this.video.paused : !this._playing; }

  /** What the canvas draws from: the video, or the last loaded server frame. */
  get drawable() {
    if (this.mode === 'video') return this.video.readyState >= 2 ? this.video : null;
    if (this.mode === 'frames') return this.img.complete && this.img.naturalWidth ? this.img : null;
    return null;
  }

  seek(t) {
    t = Math.max(0, Math.min(this.duration || 0, t));
    if (this.mode === 'video') { this.video.currentTime = t; return; }
    this._t = t;
    if (this.mode === 'frames') { this._wantFrame = t; this._nextFrame(); }
  }
  // only one frame request at a time; while it loads, remember just the newest wanted time
  _nextFrame() {
    if (this._loadingFrame || this._wantFrame === null || !this.frameSource) return;
    const t = this._wantFrame; this._wantFrame = null;
    const url = api.frameUrl(this.frameSource, t, 1280);
    if (this.img.getAttribute('src') === url) return;
    this._loadingFrame = true;
    this.img.src = url;
  }

  play() {
    if (this.mode === 'video') return this.video.play().catch(() => {});
    if (this.mode !== 'frames' || this._playing) return;
    // frames mode "plays" as a slideshow: 2 frames per second of video
    this._playing = true; this.emit('play');
    this._timer = setInterval(() => {
      if (this._t + 0.5 >= this.duration) return this.pause();
      this.seek(this._t + 0.5);
    }, 500);
  }
  pause() {
    if (this.mode === 'video') { this.video.pause(); return; }
    if (!this._playing) return;
    this._playing = false; clearInterval(this._timer); this.emit('pause');
  }
  toggle() { this.paused ? this.play() : this.pause(); }

  /** The rectangle (inside `el`) where the picture is shown, for object-fit: contain. */
  pictureRect() {
    const el = this.mode === 'frames' ? this.img : this.video;
    const vw = this.width, vh = this.height;
    if (!vw || !el.clientWidth) return null;
    const ew = el.clientWidth, eh = el.clientHeight, s = Math.min(ew / vw, eh / vh);
    return { x: el.offsetLeft + (ew - vw * s) / 2, y: el.offsetTop + (eh - vh * s) / 2, w: vw * s, h: vh * s };
  }
}
