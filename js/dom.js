// DOM helpers: element builder, icons, querying, downloads, platform and size checks.
// =====================================================================================================
// Utilities
// =====================================================================================================
export const $ = (s, root = document) => root.querySelector(s);
export const $$ = (s, root = document) => [...root.querySelectorAll(s)];

export function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'class') el.className = v;
    else if (k === 'value') el.value = v;
    else if (k === 'checked') el.checked = !!v;
    else if (v === true) el.setAttribute(k, '');
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    el.append(kid instanceof Node ? kid : String(kid));
  }
  return el;
}

const SVGNS = 'http://www.w3.org/2000/svg';
// One family: a 20 x 20 grid with a 15 x 15 live area, a 1.5 stroke, round caps and joins, corners of 2 on containers, one path each.
// A new icon is drawn to the same rules (DESIGN.md → Icons), never pasted in from another set.
const ICON_PATHS = {
  plus: 'M10 4v12M4 10h12',
  minus: 'M4 10h12',
  dots: 'M3.75 10a.75.75 0 1 0 1.5 0a.75.75 0 1 0-1.5 0M9.25 10a.75.75 0 1 0 1.5 0a.75.75 0 1 0-1.5 0M14.75 10a.75.75 0 1 0 1.5 0a.75.75 0 1 0-1.5 0',
  chevron: 'M7.5 5l5 5-5 5',
  chevronDown: 'M5 7.5l5 5 5-5',
  chevronUp: 'M5 12.5l5-5 5 5',
  folder: 'M2.5 6a2 2 0 0 1 2-2h3.2l2 2h5.8a2 2 0 0 1 2 2v6.5a2 2 0 0 1-2 2h-11a2 2 0 0 1-2-2V6Z',
  file: 'M11.5 2.5H6a2 2 0 0 0-2 2v11a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2V7l-4.5-4.5ZM11.5 2.5V7H16',
  eye: 'M2.5 10s2.75-5 7.5-5 7.5 5 7.5 5-2.75 5-7.5 5-7.5-5-7.5-5ZM7.75 10a2.25 2.25 0 1 0 4.5 0a2.25 2.25 0 1 0-4.5 0',
  eyeOff: 'M2.5 10s2.75-5 7.5-5 7.5 5 7.5 5-2.75 5-7.5 5-7.5-5-7.5-5ZM4 4l12 12',
  x: 'M5 5l10 10M15 5 5 15',
  compare: 'M3.5 7h13M13.5 4l3 3-3 3M16.5 13h-13M6.5 10l-3 3 3 3',
  requests: 'M3.5 7h13M13.5 4l3 3-3 3M16.5 13h-13M6.5 10l-3 3 3 3',
  check: 'M2.5 10a7.5 7.5 0 1 0 15 0a7.5 7.5 0 1 0-15 0M6.5 10.25l2.5 2.5 4.5-5',
  tick: 'M4 10.5l4 4 8-9',
  refresh: 'M16.5 10a6.5 6.5 0 1 1-2-4.7M15 2.5v3h-3',
  alert: 'M10 3.5 17 16H3l7-12.5ZM10 8.5V12M10 14.25h.01',
  info: 'M2.5 10a7.5 7.5 0 1 0 15 0a7.5 7.5 0 1 0-15 0M10 9.5V14M10 6.5h.01',
  trash: 'M3.5 5.5h13M8 5.5V4a1 1 0 0 1 1-1h2a1 1 0 0 1 1 1v1.5M5 5.5l.7 9.6a1.5 1.5 0 0 0 1.5 1.4h5.6a1.5 1.5 0 0 0 1.5-1.4L15 5.5M8.5 9v4.5M11.5 9v4.5',
  play: 'M6 4.2v11.6a.7.7 0 0 0 1.06.6l9.4-5.8a.7.7 0 0 0 0-1.2L7.06 3.6A.7.7 0 0 0 6 4.2Z',
  send: 'M17 3 3 8.5l5.5 2.5 2.5 5.5L17 3ZM8.5 11 17 3',
  pulse: 'M2.5 10H6l2-5 4 10 2-5h3.5',
  robot: 'M6 7h8a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2ZM10 7V3.5M8 11v1.5M12 11v1.5M2.5 11v2M17.5 11v2',
  server: 'M4.5 3.5h11A1.5 1.5 0 0 1 17 5v2.5A1.5 1.5 0 0 1 15.5 9h-11A1.5 1.5 0 0 1 3 7.5V5a1.5 1.5 0 0 1 1.5-1.5ZM4.5 11h11a1.5 1.5 0 0 1 1.5 1.5V15a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 3 15v-2.5A1.5 1.5 0 0 1 4.5 11ZM6 6.25h.01M6 13.75h.01',
  doc: 'M11.5 2.5H6a2 2 0 0 0-2 2v11a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2V7l-4.5-4.5ZM11.5 2.5V7H16M7 11h6M7 14h4',
  contrast: 'M2.5 10a7.5 7.5 0 1 0 15 0a7.5 7.5 0 1 0-15 0M10 2.5v15M10 6a4 4 0 0 1 0 8',
  branch: 'M4.25 4.5a1.75 1.75 0 1 0 3.5 0a1.75 1.75 0 1 0-3.5 0M4.25 15.5a1.75 1.75 0 1 0 3.5 0a1.75 1.75 0 1 0-3.5 0M12.25 6.5a1.75 1.75 0 1 0 3.5 0a1.75 1.75 0 1 0-3.5 0M6 6.25v7.5M14 8.25V9a2.5 2.5 0 0 1-2.5 2.5h-3a2.5 2.25 0 0 0-2.5 2.25',
  user: 'M7 7a3 3 0 1 0 6 0a3 3 0 1 0-6 0M4.5 16.5c.8-3 3-4.5 5.5-4.5s4.7 1.5 5.5 4.5',
  gear: 'M10 2.5l6.5 3.75v7.5L10 17.5l-6.5-3.75v-7.5L10 2.5ZM7.5 10a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0-5 0',
  sidebar: 'M5 4h10a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM8 4v12',
  terminal: 'M4.5 4h11a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-11a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM6 8l2.5 2L6 12M10.5 12.5H14',
  update: 'M10 13V3.5M6 7.5l4-4 4 4M4 16.5h12',
  upload: 'M10 13V3.5M6 7.5l4-4 4 4M4 16.5h12',
  download: 'M10 3v9.5M6 8.5l4 4 4-4M4 16.5h12',
  layers: 'M10 3l7 3.75-7 3.75-7-3.75L10 3ZM3 10.25 10 14l7-3.75M3 13.5l7 3.75 7-3.75',
  stop: 'M6.5 5h7A1.5 1.5 0 0 1 15 6.5v7a1.5 1.5 0 0 1-1.5 1.5h-7A1.5 1.5 0 0 1 5 13.5v-7A1.5 1.5 0 0 1 6.5 5Z',
  search: 'M3.5 9a5.5 5.5 0 1 0 11 0a5.5 5.5 0 1 0-11 0M12.9 12.9l4.1 4.1',
  copy: 'M9 7h5.5a2 2 0 0 1 2 2v5.5a2 2 0 0 1-2 2H9a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2ZM4 13.5a1.5 1.5 0 0 1-.5-1.1V5.5a2 2 0 0 1 2-2h6.9a1.5 1.5 0 0 1 1.1.5',
  edit: 'M13.5 3.5l3 3L7 16H4v-3l9.5-9.5ZM11.5 5.5l3 3',
  lock: 'M6.5 9h7a2 2 0 0 1 2 2v4a2 2 0 0 1-2 2h-7a2 2 0 0 1-2-2v-4a2 2 0 0 1 2-2ZM7 9V6.5a3 3 0 0 1 6 0V9',
  external: 'M8.5 4.5H6a2 2 0 0 0-2 2V14a2 2 0 0 0 2 2h7.5a2 2 0 0 0 2-2v-2.5M11.5 3.5h5v5M16.5 3.5l-7 7',
  history: 'M2.5 10a7.5 7.5 0 1 0 15 0a7.5 7.5 0 1 0-15 0M10 5.5V10l3 2',
  environment: 'M2.5 10a7.5 7.5 0 1 0 15 0a7.5 7.5 0 1 0-15 0M2.5 10h15M10 2.5c2.2 2 3.3 4.5 3.3 7.5s-1.1 5.5-3.3 7.5c-2.2-2-3.3-4.5-3.3-7.5s1.1-5.5 3.3-7.5Z',
  sliders: 'M3 6h7M14 6h3M3 14h3M10 14h7M10 6a2 2 0 1 0 4 0a2 2 0 1 0-4 0M6 14a2 2 0 1 0 4 0a2 2 0 1 0-4 0',
  key: 'M3 13.5a3.5 3.5 0 1 0 7 0a3.5 3.5 0 1 0-7 0M9 11l7.5-7.5M14 6l2 2M11.5 8.5 13 10',
  code: 'M7 6l-4 4 4 4M13 6l4 4-4 4M11.5 4l-3 12',
  link: 'M8.5 11.5a3 3 0 0 0 4.24 0l3-3a3 3 0 0 0-4.24-4.24l-1 1M11.5 8.5a3 3 0 0 0-4.24 0l-3 3a3 3 0 0 0 4.24 4.24l1-1',
  save: 'M5 3.5h8.5l3 3V15a1.5 1.5 0 0 1-1.5 1.5H5A1.5 1.5 0 0 1 3.5 15V5A1.5 1.5 0 0 1 5 3.5ZM6.5 3.5v4h6v-4M6.5 16.5v-5h7v5',
  filter: 'M3 5h14M5.5 10h9M8 15h4',
  bookmark: 'M5.5 3.5h9a1 1 0 0 1 1 1V17L10 13.5 4.5 17V4.5a1 1 0 0 1 1-1ZM10 6.5v4M8 8.5h4',
  expand: 'M11.5 3.5h5v5M16.5 3.5 11 9M8.5 16.5h-5v-5M3.5 16.5 9 11',
  foldAll: 'M3.5 10h13M7 3.5l3 3 3-3M7 16.5l3-3 3 3',   // blocks collapse onto their line
  unfoldAll: 'M3.5 10h13M7 6.5l3-3 3 3M7 13.5l3 3 3-3',  // and open out again
  collapse: 'M16.5 8.5h-5v-5M11.5 8.5 17 3M3.5 11.5h5v5M8.5 11.5 3 17',
};
const ICONS = Object.fromEntries(Object.entries(ICON_PATHS).map(([k, d]) => [k, `<path d="${d}" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>`]));
export function icon(name) {
  const s = document.createElementNS(SVGNS, 'svg');
  s.setAttribute('viewBox', '0 0 20 20');
  s.setAttribute('aria-hidden', 'true');
  s.innerHTML = ICONS[name]; // static, trusted markup
  return s;
}

export function download(filename, data, type = 'application/json') {
  const blob = data instanceof Blob ? data : new Blob([data], { type });
  const a = h('a', { href: URL.createObjectURL(blob), download: filename });
  document.body.append(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 500);
}
const IS_MAC = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
export const MOD = IS_MAC ? '⌘' : 'Ctrl';

export const isPhone = () => matchMedia('(max-width: 600px)').matches;
/** The text scale currently applied (a Settings preview included). */
export const cssScale = () => Number(getComputedStyle(document.documentElement).getPropertyValue('--text-scale')) || 1;
/** CodeMirror can't measure itself while hidden: refresh the editors inside a pane once it is shown. */
export function refreshEditors(root) { $$('.CodeMirror', root).forEach((el) => el.CodeMirror && el.CodeMirror.refresh()); }
