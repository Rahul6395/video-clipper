// Caption logic with no browser code in it (so the tests can run it with Node):
// grouping words into chunks, editing a chunk's text while keeping word timings, split / merge,
// find & replace, and the display tools (UPPERCASE, remove filler words, censor).
//
// A word:  {text, start, end, prob}            times are SOURCE-video seconds
// A chunk: {id, start, end, words: [word...]}   what is on screen at one time

export const FILLERS = ['um', 'umm', 'uh', 'uhh', 'uhm', 'erm', 'er', 'hmm', 'hm', 'mm', 'ah', 'matlab', 'yaani'];
const PAUSE = 0.4;                                   // a gap longer than this starts a new chunk
const ENDS = /[.!?…।]$|[,;:]$/;                     // a word ending a sentence / clause ends a chunk

let nextId = 1;
const newId = () => `c${Date.now().toString(36)}${(nextId++).toString(36)}`;
const bare = (t) => t.toLowerCase().replace(/[^\p{L}\p{N}']/gu, '');

/**
 * Group words into chunks.
 * opts: {by: 'words'|'chars', maxWords: 1-5, maxChars: n}
 * A chunk ends when it is full, after a pause > 0.4 s, or after punctuation.
 */
export function groupWords(words, { by = 'words', maxWords = 3, maxChars = 18 } = {}) {
  const chunks = [];
  let cur = [];
  const flush = () => {
    if (cur.length) chunks.push({ id: newId(), start: cur[0].start, end: cur[cur.length - 1].end, words: cur });
    cur = [];
  };
  for (const w of words) {
    if (cur.length) {
      const prev = cur[cur.length - 1];
      const len = cur.map((x) => x.text).join(' ').length + 1 + w.text.length;
      const full = by === 'words' ? cur.length >= maxWords : len > maxChars;
      if (full || w.start - prev.end > PAUSE || ENDS.test(prev.text)) flush();
    }
    cur.push({ ...w });
  }
  flush();
  // a chunk stays on screen until the next one starts (if the gap is short), so it doesn't flicker
  for (let i = 0; i < chunks.length - 1; i++) {
    const gap = chunks[i + 1].start - chunks[i].end;
    if (gap > 0 && gap <= PAUSE) chunks[i].end = chunks[i + 1].start;
  }
  return chunks;
}

/**
 * New text for a chunk. Same number of words: every word keeps its time.
 * Different number: the chunk's time is shared out evenly (by word length).
 */
export function editChunkText(chunk, text) {
  const parts = text.trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return { ...chunk, words: [] };
  if (parts.length === chunk.words.length) {
    return { ...chunk, words: chunk.words.map((w, i) => ({ ...w, text: parts[i], prob: parts[i] === w.text ? w.prob : 1 })) };
  }
  const total = parts.reduce((n, p) => n + p.length + 1, 0), span = chunk.end - chunk.start;
  let t = chunk.start;
  const words = parts.map((p) => {
    const d = span * (p.length + 1) / total;
    const w = { text: p, start: +t.toFixed(3), end: +(t + d).toFixed(3), prob: 1 };
    t += d;
    return w;
  });
  return { ...chunk, words };
}

/** Split a chunk before word number `at` (default: the middle). */
export function splitChunk(chunk, at = Math.ceil(chunk.words.length / 2)) {
  if (chunk.words.length < 2 || at <= 0 || at >= chunk.words.length) return [chunk];
  const a = chunk.words.slice(0, at), b = chunk.words.slice(at);
  return [{ id: chunk.id, start: chunk.start, end: b[0].start, words: a },
          { id: newId(), start: b[0].start, end: chunk.end, words: b }];
}

export function mergeChunks(a, b) {
  return { id: a.id, start: Math.min(a.start, b.start), end: Math.max(a.end, b.end), words: [...a.words, ...b.words] };
}

/** Set a chunk's start or end; keep start < end and the words inside it. */
export function setChunkTime(chunk, which, t) {
  const c = { ...chunk, words: chunk.words.map((w) => ({ ...w })) };
  if (which === 'start') c.start = Math.min(t, c.end - 0.05); else c.end = Math.max(t, c.start + 0.05);
  for (const w of c.words) {
    w.start = Math.min(Math.max(w.start, c.start), c.end - 0.01);
    w.end = Math.max(Math.min(w.end, c.end), w.start + 0.01);
  }
  return c;
}

/** Find & replace in every chunk (whole words, any case). Returns {chunks, count}. */
export function findReplace(chunks, find, replace) {
  const f = find.trim();
  if (!f) return { chunks, count: 0 };
  const esc = f.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const re = new RegExp(`(^|[^\\p{L}\\p{N}])(${esc})(?=$|[^\\p{L}\\p{N}])`, 'giu');
  let count = 0;
  const out = chunks.map((c) => {
    const text = c.words.map((w) => w.text).join(' ');
    const next = text.replace(re, (m, pre) => { count++; return pre + replace; });
    return next === text ? c : editChunkText(c, next);
  }).filter((c) => c.words.length);
  return { chunks: out, count };
}

/**
 * What is shown (not stored): UPPERCASE, filler words removed, censored words -> ****.
 * tools: {uppercase, removeFillers, censor: "word1, word2"}
 */
export function applyTools(chunks, tools = {}) {
  const censor = new Set((tools.censor || '').split(',').map(bare).filter(Boolean));
  const out = [];
  for (const c of chunks) {
    let words = c.words;
    if (tools.removeFillers) words = words.filter((w) => !FILLERS.includes(bare(w.text)));
    words = words.map((w) => {
      let text = w.text;
      if (censor.has(bare(text))) text = text.replace(/[\p{L}\p{N}]+/u, (m) => '*'.repeat(Math.max(4, m.length)));
      if (tools.uppercase) text = text.toUpperCase();
      return text === w.text ? w : { ...w, text };
    });
    if (words.length) out.push({ ...c, words });
  }
  return out;
}

/** The chunk on screen at source time t (or null). */
export function chunkAt(chunks, t) {
  return chunks.find((c) => t >= c.start && t < c.end) || null;
}
