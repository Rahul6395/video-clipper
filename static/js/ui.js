// Small helpers used everywhere: DOM lookup, formatting, toasts, keyboard focus checks.

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
export const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
export const round = (v, step = 0.1) => Math.round(v / step) * step;
export const r4 = (v) => Math.round(v * 10000) / 10000;

/** 75.25 -> "1:15.3"  (tenths shown) */
export function fmtTime(t, tenths = true) {
  t = Math.max(0, t || 0);
  const h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = t % 60;
  const ss = tenths ? s.toFixed(1).padStart(4, '0') : String(Math.floor(s)).padStart(2, '0');
  return h ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${m}:${ss}`;
}

export function fmtBytes(n) {
  if (!n && n !== 0) return '';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(i > 1 ? 1 : 0)} ${u[i]}`;
}

export function fmtDuration(sec) {
  if (!isFinite(sec)) return '—';
  sec = Math.max(0, Math.round(sec));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return h ? `${h} h ${m} min` : m ? `${m} min ${s} s` : `${s} s`;
}

/** Show a short message in the corner (instead of alert()). type: info | ok | warn | err */
export function toast(msg, type = 'info', ms = 4000) {
  const box = $('#toasts');
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => el.remove(), ms);
}

/** True while the user is typing in a box (checkboxes / radio buttons / sliders don't count). */
export function isTyping(el = document.activeElement) {
  if (!el) return false;
  if (/SELECT|TEXTAREA/.test(el.tagName) || el.isContentEditable) return true;
  return el.tagName === 'INPUT' && /^(text|number|search|email|url|password|tel)$/.test(el.type);
}

/** Make a segmented control (radio buttons) from {value: label}. */
export function buildSeg(container, name, options, onChange) {
  container.innerHTML = '';
  for (const [value, label] of Object.entries(options)) {
    const l = document.createElement('label');
    l.innerHTML = `<input type="radio" name="${name}" value="${value}">`;
    l.append(label);
    l.querySelector('input').addEventListener('change', () => onChange(value));
    container.appendChild(l);
  }
}
export function setSeg(container, value) {
  for (const i of container.querySelectorAll('input')) i.checked = i.value === value;
}

/** Set an input's value only if the user is not editing it right now. */
export function setVal(el, v) {
  if (el && el !== document.activeElement && String(el.value) !== String(v)) el.value = v;
}

export function debounce(fn, ms) {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}
