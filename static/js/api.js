// All calls to the server in one place.

async function json(res) {
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { /* not JSON */ }
  if (!res.ok) {
    const d = data && data.detail;
    const msg = Array.isArray(d) ? d.map((x) => x.msg).join(', ') : d || text || `Request failed (${res.status})`;
    const err = new Error(msg);
    err.status = res.status;
    throw err;
  }
  return data;
}

const post = (url, body) => fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body) }).then(json);

export const api = {
  config: () => fetch('/api/config').then(json),

  // chunked upload
  createSource: (filename, size) => post('/api/sources', { filename, size }),
  sourceStatus: (id) => fetch(`/api/sources/${id}`).then(json),
  putChunk: (id, index, blob, signal) => fetch(`/api/sources/${id}/chunk?index=${index}`,
    { method: 'PUT', body: blob, signal, headers: { 'Content-Type': 'application/octet-stream' } }).then(json),
  completeSource: (id) => fetch(`/api/sources/${id}/complete`, { method: 'POST' }).then(json),
  frameUrl: (id, t, w = 640) => `/api/sources/${id}/frame?t=${(Math.round(t * 10) / 10).toFixed(1)}&w=${w}`,
  fileUrl: (id) => `/api/sources/${id}/file`,

  // logos, frames, layer images
  uploadAsset(file) {
    const fd = new FormData();
    fd.append('file', file);
    return fetch('/api/assets', { method: 'POST', body: fd }).then(json);
  },
  assetUrl: (id) => `/api/assets/${id}`,

  // export
  render: (spec) => post('/api/render', spec),
  job: (id) => fetch(`/api/jobs/${id}`).then(json),
  downloadUrl: (id) => `/api/jobs/${id}/download`,
};
