// Prints what static/js/layouts.js computes for some cases, so a Python test can check that the
// preview and the renderer (app/render/layout.py) agree. Used by tests/test_split_layout.py.
//   node layouts_dump.mjs cases.json   -> JSON on stdout
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const root = new URL('../../', import.meta.url);
const layoutsFile = fileURLToPath(new URL('app/render/layouts.json', root));
// layouts.js loads /api/layouts with fetch(): give it the file instead
globalThis.fetch = async () => ({ json: async () => JSON.parse(readFileSync(layoutsFile, 'utf8')) });

const L = await import(new URL('static/js/layouts.js', root));
await L.loadLayouts();

const cases = JSON.parse(readFileSync(process.argv[2], 'utf8'));
const out = cases.map((c) => {
  const rects = L.slotRects(c.layout, c.W, c.H);
  return { rects: rects.map(({ name, x, y, w, h }) => ({ name, x, y, w, h })),
           overlaps: L.overlaps(c.layout, rects, c.iw, c.ih) };
});
process.stdout.write(JSON.stringify(out));
