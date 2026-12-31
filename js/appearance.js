// Appearance settings applied to the page: theme, fonts, density, layout.
import { $, isPhone } from './dom.js';
import { state } from './state.js';
import { updateDock } from './dialog.js';
import { initResizers } from './resizers.js';

export const DENSITY = { compact: 0.875, comfortable: 1, spacious: 1.125 };
export const UI_FONTS = {
  geist: ['Geist', '"Geist", system-ui, sans-serif'],
  system: ['System', 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif'],
  humanist: ['Humanist', '"Avenir Next", "Segoe UI Variable Text", "Segoe UI", Ubuntu, sans-serif'],
};
export const CODE_FONTS = {
  'geist-mono': ['Geist Mono', '"Geist Mono", ui-monospace, monospace'],
  system: ['System mono', 'ui-monospace, "SF Mono", "Cascadia Code", Consolas, monospace'],
  menlo: ['Menlo / Monaco', 'Menlo, Monaco, "DejaVu Sans Mono", monospace'],
};
// [light, dark] pairs chosen for AA contrast on each theme's panels
export const ACCENTS = { indigo: ['#4f46e5', '#818cf8'], blue: ['#2560cf', '#6b9cff'], violet: ['#6d44c9', '#b08cff'], teal: ['#0f766e', '#2dd4bf'], orange: ['#b4540a', '#f59e42'], pink: ['#be185d', '#f472b6'] };
export const clampNum = (v, lo, hi, d) => { const n = Number(v); return Number.isFinite(n) ? Math.min(hi, Math.max(lo, n)) : d; };

/** Text size, code size, density, layout and line wrapping: all CSS custom properties, so they apply instantly. */
export function applyAppearance(s = state.settings) {
  const root = document.documentElement;
  root.style.setProperty('--text-scale', String(clampNum(s.textScale, 0.8, 1.5, 1)));
  root.style.setProperty('--code-size', `${clampNum(s.codeSize, 10, 24, 13)}px`);
  root.style.setProperty('--d', String(clampNum(s.densityScale ?? DENSITY[s.density] ?? 1, 0.75, 1.4, 1)));
  root.dataset.sendStyle = s.sendStyle === 'method' ? 'method' : 'accent';
  root.style.setProperty('--code-lh', String(clampNum(s.lineHeight, 1.3, 1.9, 1.6)));
  root.style.setProperty('--font-ui', (UI_FONTS[s.uiFont] || UI_FONTS.geist)[1]);
  root.style.setProperty('--font-code', (CODE_FONTS[s.codeFont] || CODE_FONTS['geist-mono'])[1]);
  const dark = effectiveTheme(s) === 'dark';
  const accent = s.accent === 'custom' && /^#[0-9a-f]{6}$/i.test(s.accentCustom || '') ? s.accentCustom : (ACCENTS[s.accent] || ACCENTS.indigo)[dark ? 1 : 0];
  root.style.setProperty('--focus', accent);
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(accent.slice(i, i + 2), 16) / 255).map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  root.style.setProperty('--on-accent', 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.18 ? '#0d1520' : '#ffffff'); // readable text on the accent
  root.dataset.tabStyle = s.tabStyle === 'accent' ? 'accent' : 'subtle';
  root.dataset.side = s.sidePosition === 'right' ? 'right' : 'left';
  root.dataset.sideHidden = String(!!s.sideHidden);
  const tab = Number(s.tabSize) || 2;
  document.querySelectorAll('.CodeMirror').forEach((el) => {
    const cm = el.CodeMirror;
    if (!cm) return;
    cm.setOption('tabSize', tab);
    cm.setOption('indentUnit', tab);
    if (el.closest('.code-editor.fill, #bodyEditor')) cm.setOption('lineWrapping', s.wrap !== false);
  });
  document.querySelectorAll('.CodeMirror').forEach((el) => el.CodeMirror && el.CodeMirror.refresh());
  root.dataset.layout = s.layout === 'stacked' ? 'stacked' : 'auto';
  root.dataset.wrap = s.wrap === false ? 'off' : 'on';
  if (initResizers.autoStack) initResizers.autoStack();
  if (initResizers.refresh) initResizers.refresh();
  if (typeof updateDock === 'function') requestAnimationFrame(updateDock); // text size changes the drawer's width
  if (initResizers.showSide) initResizers.showSide(); // re-derive from your stored width; the text-size minimum is applied, never saved
  if (!isPhone()) { $('#btnSide')?.setAttribute('aria-expanded', String(!s.sideHidden)); $('#btnSide')?.setAttribute('aria-label', s.sideHidden ? 'Show sidebar' : 'Hide sidebar'); }
}

export function applyTheme() {
  const t = state.settings.theme;
  if (t === 'light' || t === 'dark') document.documentElement.dataset.theme = t;
  else delete document.documentElement.dataset.theme;
  if (typeof applyAppearance === 'function' && document.body) applyAppearance(); // accent colour depends on the theme
  fitWindowChrome();
}
/** The desktop app (desktop.py): the window's title bar follows the theme. On macOS the header makes room for the
 *  window's buttons (data-shell="inset"); on Windows 11 the header is the title bar and has its own window buttons
 *  (data-shell="controls"). */
export function fitWindowChrome() {
  const shell = window.pywebview && window.pywebview.api;
  if (!shell || !shell.window_chrome) return;
  shell.window_chrome(effectiveTheme()).then((mode) => {
    if (mode === 'inset' || mode === 'controls') document.documentElement.dataset.shell = mode;
    else delete document.documentElement.dataset.shell;
    $('#winControls').hidden = mode !== 'controls';
    fitZoomButton();
  }).catch(() => {});
}
/** Windows: the header's maximise button says what it does now. A maximised window's page is as wide as the screen. */
const isZoomed = () => outerWidth >= screen.availWidth && outerHeight >= screen.availHeight;
export function fitZoomButton() {
  const b = $('#winZoom'), label = isZoomed() ? 'Restore' : 'Maximise';
  b.setAttribute('aria-label', label);
  b.dataset.zoomed = String(isZoomed());
}
/** Windows: a click on one of the header's window buttons. Also with a modal dialog open, which makes the page behind it
 *  inert: the click then lands on the dialog's backdrop, over the button. Capturing, so the dialog doesn't close too. */
export function windowButtonClick(e) {
  const box = $('#winControls');
  if (box.hidden) return;
  const hit = [...box.children].find((b) => {
    if (e.detail === 0) return b === e.target.closest?.('button'); // pressed with the keyboard: no position
    const r = b.getBoundingClientRect();
    return e.clientX >= r.left && e.clientX < r.right && e.clientY >= r.top && e.clientY < r.bottom;
  });
  if (!hit) return;
  e.preventDefault(); e.stopPropagation();
  const name = hit.id === 'winZoom' ? (isZoomed() ? 'restore' : 'maximise') : hit.id === 'winClose' ? 'close' : 'minimise';
  window.pywebview.api.window_command(name).catch(() => {});
}
/** Double-clicking the header's empty space maximises the desktop window, or puts it back (macOS: zoom). */
export function zoomWindow(e) {
  const shell = window.pywebview && window.pywebview.api;
  if (shell && shell.window_zoom && e.target === e.currentTarget) shell.window_zoom().catch(() => {});
}
export function effectiveTheme(s = state.settings) {
  const t = s.theme;
  if (t === 'light' || t === 'dark') return t;
  return matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}
