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

const send = (method) => (url, body) => fetch(url, { method, headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body) }).then(json);
const patchJ = send('PATCH'), putJ = send('PUT');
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

  // auto clips (best moments)
  momentsLlm: (count, maxLen) => fetch(`/api/moments/llm?count=${count}&max_len=${maxLen}`).then(json),
  findMoments: (id, settings) => post(`/api/sources/${id}/moments`, settings),
  moments: (id) => fetch(`/api/sources/${id}/moments`).then(json),
  patchMoment: (id, mid, body) => fetch(`/api/sources/${id}/moments/${mid}`, { method: 'PATCH',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(json),
  moreMoments: (id, count) => post(`/api/sources/${id}/moments/more`, count ? { count } : {}),
  addMoment: (id, start, end) => post(`/api/sources/${id}/moments/add`, { start, end }),
  transcript: (id) => fetch(`/api/sources/${id}/transcript`).then(json),

  // publish kit (titles, hooks, description, hashtags, tags, thumbnail texts)
  profile: () => fetch('/api/profile').then(json),
  saveProfile: (body) => putJ('/api/profile', body),
  patchSource: (id, body) => patchJ(`/api/sources/${id}`, body),
  kitEstimate: (clips, seconds) => fetch(`/api/publish-kit/estimate?clips=${clips}&seconds=${Math.round(seconds)}`).then(json),
  kit: (cid) => fetch(`/api/clips/${cid}/publish-kit`).then(json),
  genKit: (cid, body) => post(`/api/clips/${cid}/publish-kit`, body),
  patchKit: (cid, fields) => patchJ(`/api/clips/${cid}/publish-kit`, { fields }),
  regenKit: (cid, body) => post(`/api/clips/${cid}/publish-kit/regenerate`, body),
  kitBatch: (sid, body) => post(`/api/sources/${sid}/publish-kit/batch`, body),
  thumbCandidates: (cid, body) => post(`/api/clips/${cid}/thumbnails`, body),
  thumbRender: (cid, spec) => post(`/api/clips/${cid}/thumbnail/render`, spec),
  thumbFiles: (cid) => fetch(`/api/clips/${cid}/thumbnail`).then(json),

  // export
  render: (spec) => post('/api/render', spec),
  job: (id) => fetch(`/api/jobs/${id}`).then(json),
  downloadUrl: (id) => `/api/jobs/${id}/download`,
  exportBatch: (body) => post('/api/exports/batch', body),
  batch: (id) => fetch(`/api/exports/batch/${id}`).then(json),
};
