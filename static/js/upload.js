// Chunked, resumable upload.
//
//   const up = new Uploader(file, { sourceId })   // sourceId: continue an earlier upload
//   up.on('progress', s => ...)  s = {sent, total, speed, eta}
//   up.on('created', id => ...)  up.on('done', info => ...)  up.on('error', err => ...)
//   await up.start()
//
// 3 chunks are sent at the same time. A failed chunk is retried (with a growing pause);
// if it keeps failing the upload stops with an error and start() can be called again to resume.

import { api } from './api.js';

const PARALLEL = 3;
const RETRIES = 5;

export class Uploader {
  constructor(file, { sourceId = null } = {}) {
    this.file = file;
    this.sourceId = sourceId;
    this.handlers = {};
    this.running = false;
    this.aborter = null;
    this.samples = [];   // [time, bytesSent] for the speed estimate
  }

  on(ev, fn) { (this.handlers[ev] ||= []).push(fn); return this; }
  emit(ev, data) { (this.handlers[ev] || []).forEach((fn) => fn(data)); }

  stop() { this.running = false; this.aborter?.abort(); }

  async start() {
    if (this.running) return;
    this.running = true;
    this.aborter = new AbortController();
    try {
      // 1. create the upload, or ask the server which chunks it already has
      let meta = null;
      if (this.sourceId) {
        try { meta = await api.sourceStatus(this.sourceId); } catch (e) { if (e.status !== 404) throw e; }
      }
      if (!meta) {
        meta = await api.createSource(this.file.name, this.file.size);
        this.sourceId = meta.id;
        this.emit('created', meta.id);
      }
      if (meta.status === 'ready') {               // already complete earlier
        this.emit('progress', { sent: this.file.size, total: this.file.size, speed: 0, eta: 0 });
        this.emit('done', meta.info);
        return;
      }

      // 2. send the missing chunks
      const cs = meta.chunk_size;
      const have = new Set(meta.received);
      const todo = [];
      for (let i = 0; i < meta.total_chunks; i++) if (!have.has(i)) todo.push(i);
      let sent = meta.received_bytes || 0;
      this.samples = [[performance.now(), sent]];
      this.report(sent);

      const worker = async () => {
        while (this.running && todo.length) {
          const i = todo.shift();
          const blob = this.file.slice(i * cs, Math.min(this.file.size, (i + 1) * cs));
          await this.sendChunk(i, blob);
          sent += blob.size;
          this.report(sent);
        }
      };
      await Promise.all(Array.from({ length: PARALLEL }, worker));
      if (!this.running) return;

      // 3. finish: the server checks the file and reads the video info
      this.emit('finishing');
      const info = await api.completeSource(this.sourceId);
      this.emit('done', info);
    } catch (e) {
      if (e.name !== 'AbortError') this.emit('error', e);
    } finally {
      this.running = false;
    }
  }

  async sendChunk(i, blob) {
    for (let attempt = 0; ; attempt++) {
      try {
        return await api.putChunk(this.sourceId, i, blob, this.aborter.signal);
      } catch (e) {
        // 4xx = our mistake, retrying won't help. Network errors / 5xx: try again.
        if (e.name === 'AbortError' || (e.status >= 400 && e.status < 500) || attempt >= RETRIES) throw e;
        await new Promise((r) => setTimeout(r, 500 * 2 ** attempt));
      }
    }
  }

  report(sent) {
    const now = performance.now();
    this.samples.push([now, sent]);
    while (this.samples.length > 2 && now - this.samples[0][0] > 8000) this.samples.shift();   // last ~8 s
    const [t0, b0] = this.samples[0];
    const speed = now - t0 > 300 ? (sent - b0) / ((now - t0) / 1000) : 0;
    const eta = speed > 0 ? (this.file.size - sent) / speed : Infinity;
    this.emit('progress', { sent, total: this.file.size, speed, eta });
  }
}
