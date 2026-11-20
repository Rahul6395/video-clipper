// Tests for static/js/captions-core.js (the browser's caption logic), run with Node by tests/test_captions.py.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  applyTools, chunkAt, editChunkText, findReplace, groupWords, mergeChunks, setChunkTime, splitChunk,
} from '../../static/js/captions-core.js';

const W = (text, start, end, prob = 0.9) => ({ text, start, end, prob });
// "Hello world. this is a test of the video, and um it works" with a long pause before "and"
const words = [
  W('Hello', 0.0, 0.4), W('world.', 0.4, 0.9), W('this', 1.0, 1.2), W('is', 1.2, 1.3), W('a', 1.3, 1.4),
  W('test', 1.4, 1.8), W('of', 1.8, 1.9), W('the', 1.9, 2.0), W('video,', 2.0, 2.5), W('and', 3.5, 3.7),
  W('um', 3.7, 3.9, 0.3), W('it', 3.9, 4.0), W('works', 4.0, 4.4),
];
const texts = (chunks) => chunks.map((c) => c.words.map((w) => w.text).join(' '));

test('group by max words, breaking on punctuation and pauses', () => {
  const c = groupWords(words, { by: 'words', maxWords: 3 });
  assert.deepEqual(texts(c), ['Hello world.', 'this is a', 'test of the', 'video,', 'and um it', 'works']);
  assert.equal(c[0].start, 0); assert.equal(c[1].end, 1.4);        // short gap closed: ends when the next starts
  assert.equal(c[3].end, 2.5);                                       // 1 s pause: not stretched
});

test('group by max characters', () => {
  const c = groupWords(words, { by: 'words', maxWords: 5 });
  assert.deepEqual(texts(c), ['Hello world.', 'this is a test of', 'the video,', 'and um it works']);
  const d = groupWords(words, { by: 'chars', maxChars: 10 });
  assert.ok(d.every((x) => x.words.map((w) => w.text).join(' ').length <= 10 || x.words.length === 1));
});

test('editing text keeps word timings when the word count is the same', () => {
  const [c] = groupWords(words.slice(2, 5), { maxWords: 3 });
  const e = editChunkText(c, 'This IS a');
  assert.deepEqual(e.words.map((w) => [w.text, w.start, w.end]), [['This', 1.0, 1.2], ['IS', 1.2, 1.3], ['a', 1.3, 1.4]]);
});

test('editing to a different number of words spreads the time evenly', () => {
  const c = { id: 'x', start: 1, end: 3, words: [W('one', 1, 2), W('two', 2, 3)] };
  const e = editChunkText(c, 'aa bb cc dd');
  assert.equal(e.words.length, 4);
  assert.equal(e.words[0].start, 1); assert.ok(Math.abs(e.words[3].end - 3) < 0.01);
  for (let i = 1; i < 4; i++) assert.ok(Math.abs(e.words[i].start - e.words[i - 1].end) < 0.001);
});

test('split, merge, set times', () => {
  const c = { id: 'x', start: 0, end: 2, words: [W('a', 0, .5), W('b', .5, 1), W('c', 1, 1.5), W('d', 1.5, 2)] };
  const [a, b] = splitChunk(c);
  assert.deepEqual(texts([a, b]), ['a b', 'c d']);
  assert.equal(a.end, 1); assert.equal(b.start, 1); assert.notEqual(a.id, b.id);
  assert.deepEqual(texts([mergeChunks(a, b)]), ['a b c d']);
  const t = setChunkTime(c, 'end', 1.2);
  assert.equal(t.end, 1.2); assert.ok(t.words.every((w) => w.end <= 1.2 && w.start < w.end));
  assert.equal(setChunkTime(c, 'start', 5).start, 1.95);           // start can't pass the end
});

test('find & replace whole words, any case', () => {
  const c = groupWords(words, { maxWords: 3 });
  const r = findReplace(c, 'TEST', 'demo');
  assert.equal(r.count, 1);
  assert.ok(texts(r.chunks).includes('demo of the'));
  assert.equal(findReplace(c, 'es', 'x').count, 0);                 // not inside a word
  assert.equal(findReplace(c, '', 'x').count, 0);
});

test('tools: uppercase, filler words, censor', () => {
  const c = groupWords(words, { maxWords: 3 });
  const out = applyTools(c, { uppercase: true, removeFillers: true, censor: 'Works, video' });
  assert.deepEqual(texts(out), ['HELLO WORLD.', 'THIS IS A', 'TEST OF THE', '*****,', 'AND IT', '*****']);
  assert.deepEqual(texts(c)[4], 'and um it');                        // the stored chunks are unchanged
  assert.deepEqual(texts(applyTools([{ id: 'z', start: 0, end: 1, words: [W('matlab', 0, 1)] }], { removeFillers: true })), []);
});

test('chunk at a time', () => {
  const c = groupWords(words, { maxWords: 3 });
  assert.equal(chunkAt(c, 1.25).words[0].text, 'this');
  assert.equal(chunkAt(c, 3.0), null);
});
