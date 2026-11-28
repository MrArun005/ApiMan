// Drag handles for the sidebar and the request/response split.
import { $, cssScale, h, refreshEditors } from './dom.js';
import { ls } from './state.js';
import { fitTabs } from './menus.js';

/** Drag handles for the sidebar and the request/response split (mouse, touch and arrow keys); sizes are remembered. */
export function initResizers() {
  const root = document.documentElement;
  const layout = ls.get('apiman:layout', {});
  if (!layout.v2) { if (!layout.reqH || layout.reqH === 50) layout.reqH = 35; layout.v2 = true; ls.set('apiman:layout', layout); }
  const save = (k, v) => { layout[k] = v; ls.set('apiman:layout', layout); };
  const stacked = () => document.documentElement.dataset.layout === 'stacked' || document.documentElement.dataset.autoStack === 'true' || matchMedia('(max-width: 600px)').matches;
  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
  const side = $('#sideResizer'), split = $('#splitResizer');
  const sideMin = () => Math.ceil(Math.min(260 * cssScale(), innerWidth <= 900 ? innerWidth * 0.35 : Infinity)); // matches --side-eff in app.css
  // Width each pane needs side by side: its full tab row (tabs + maximise + padding), never less than 320px.
  // Each pane can shrink to 320px (x text size); tabs that don't fit then move into a "More tabs" menu.
  const paneNeeds = () => [320 * cssScale(), 320 * cssScale()];
  const setSideW = (px, persist = true) => {
    px = clamp(Math.round(px), sideMin(), 640);
    root.style.setProperty('--side-w', `${px}px`);
    Object.assign(side.dataset, { now: px });
    side.setAttribute('aria-valuenow', String(px)); side.setAttribute('aria-valuetext', `${px} pixels`); side.setAttribute('aria-valuemin', String(sideMin())); side.setAttribute('aria-valuemax', '640');
    if (persist) save('side', px);
    if (initResizers.autoStack) requestAnimationFrame(() => initResizers.autoStack()); // the work area just changed width
  };
  // The share can never go below what each pane's minimum allows, so the number shown is the real size.
  const splitBounds = () => {
    const r = $('.split').getBoundingClientRect();
    const total = stacked() ? r.height : r.width;
    if (!(total > 0)) return [15, 85];
    // Each pane's minimum is what its own content needs: side by side, the whole tab row; stacked, the
    // request bars + a few rows, the response bars + 120px of body.
    const body = $('#respBody'), col = $('.resp-col');
    const respBars = body && body.offsetHeight ? col.offsetHeight - body.offsetHeight : $('#respTabs').offsetHeight + 40 * cssScale();
    const [reqMin, respMin] = stacked() ? [120 * cssScale(), respBars + 128] : paneNeeds(); // stacked: each side keeps a usable area
    const lo = Math.max(15, (reqMin / total) * 100), hi = Math.min(85, 100 - (respMin / total) * 100);
    if (lo <= hi) return [lo, hi];
    const give = Math.max(15, 100 - (respMin / total) * 100); // both minimums can't fit: the request gives way, the response keeps its room
    return [Math.min(lo, give), Math.min(lo, give)];
  };
  const setSplit = (pct, persist = true) => {
    const [lo, hi] = splitBounds();
    pct = Math.round(clamp(pct, lo, hi) * 10) / 10;
    const key = stacked() ? 'reqH' : 'req';
    root.style.setProperty(stacked() ? '--req-h' : '--req-w', `${pct}%`);
    split.dataset.now = pct;
    split.setAttribute('aria-orientation', stacked() ? 'horizontal' : 'vertical');
    split.setAttribute('aria-valuenow', String(Math.round(pct))); split.setAttribute('aria-valuetext', `${Math.round(pct)} percent`); split.setAttribute('aria-valuemin', String(Math.round(lo))); split.setAttribute('aria-valuemax', String(Math.round(hi))); // the real limits
    if (persist) save(key, pct);
    requestAnimationFrame(() => requestAnimationFrame(() => fitTabs.resp && fitTabs.resp())); // re-fold for the new width
  };
  setSideW(layout.side || 288, false);
  setSplit((stacked() ? layout.reqH || 35 : layout.req || 50), false);
  if (layout.req) root.style.setProperty('--req-w', `${layout.req}%`);
  if (layout.reqH) root.style.setProperty('--req-h', `${layout.reqH}%`);
  matchMedia('(max-width: 600px)').addEventListener('change', () => setSplit((stacked() ? layout.reqH || 35 : layout.req || 50), false));
  window.addEventListener('resize', () => requestAnimationFrame(() => setSplit(Number(split.dataset.now) || 50, false))); // re-clamp to the new window

  const drag = (el, onMove) => el.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    el.setPointerCapture(e.pointerId);
    el.classList.add('dragging');
    document.body.classList.add('resizing');
    document.body.classList.toggle('rows', el === split && stacked());
    const end = () => {
      el.classList.remove('dragging');
      document.body.classList.remove('resizing', 'rows');
      el.removeEventListener('pointermove', onMove);
      el.removeEventListener('pointerup', end);
      el.removeEventListener('pointercancel', end);
    };
    el.addEventListener('pointermove', onMove);
    el.addEventListener('pointerup', end);
    el.addEventListener('pointercancel', end);
  });
  const tip = h('div', { class: 'drag-tip', hidden: true });
  document.body.append(tip);
  const showTip = (e, text) => {
    tip.hidden = false; tip.textContent = text;
    const r = e.currentTarget && e.currentTarget.getBoundingClientRect ? e.currentTarget.getBoundingClientRect() : null;
    const rows = r && r.width > r.height; // a horizontal divider (stacked layout)
    tip.style.left = `${r && !rows ? r.right + 10 : e.clientX + 14}px`;
    tip.style.top = `${r && rows ? r.bottom + 10 : e.clientY + 14}px`;
  };
  document.addEventListener('pointerup', () => { tip.hidden = true; });
  drag(side, (e) => {
    const right = document.documentElement.dataset.side === 'right';
    setSideW(right ? innerWidth - e.clientX : e.clientX);
    showTip(e, `Sidebar ${side.dataset.now} px`);
  });
  drag(split, (e) => {
    const r = $('.split').getBoundingClientRect();
    setSplit(stacked() ? ((e.clientY - r.top) / r.height) * 100 : ((e.clientX - r.left) / r.width) * 100);
    const reqPx = Math.round((stacked() ? r.height : r.width) * Number(split.dataset.now) / 100);
    showTip(e, `${stacked() ? 'Request height' : 'Request width'} ${reqPx} px (${Math.round(split.dataset.now)}%)`);
  });
  side.addEventListener('keydown', (e) => {
    if (e.key === 'Home' || e.key === 'End') { e.preventDefault(); setSideW(e.key === 'Home' ? 0 : 640); return; } // clamped to the limits
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    e.preventDefault();
    setSideW(Number(side.dataset.now) + (e.key === 'ArrowRight' ? 1 : -1) * (e.shiftKey ? 16 : 1));
  });
  split.addEventListener('keydown', (e) => {
    const [less, more] = stacked() ? ['ArrowUp', 'ArrowDown'] : ['ArrowLeft', 'ArrowRight'];
    if (e.key === 'Home' || e.key === 'End') { e.preventDefault(); setSplit(e.key === 'Home' ? 0 : 100); return; }
    if (e.key !== less && e.key !== more) return;
    e.preventDefault();
    setSplit(Number(split.dataset.now) + (e.key === more ? 1 : -1) * (e.shiftKey ? 5 : 0.5));
  });
  side.addEventListener('dblclick', () => setSideW(288));   // double-click resets
  split.addEventListener('dblclick', () => setSplit(stacked() ? 35 : 50));
  side.title = split.title = 'Drag to resize, double-click to reset';
  initResizers.refresh = () => setSplit((stacked() ? layout.reqH || 35 : layout.req || 50), false);
  initResizers.setSide = (px) => setSideW(px);
  initResizers.showSide = () => setSideW(ls.get('apiman:layout', {}).side || 288, false);
  initResizers.snapshot = () => ({ ...ls.get('apiman:layout', {}) });
  initResizers.load = () => { // the data folder's layout replaced localStorage's
    for (const k of Object.keys(layout)) delete layout[k];
    Object.assign(layout, ls.get('apiman:layout', {}));
    if (!layout.v2) { if (!layout.reqH || layout.reqH === 50) layout.reqH = 35; layout.v2 = true; ls.set('apiman:layout', layout); }
    setSideW(layout.side || 288, false);
    root.style.setProperty('--req-w', `${layout.req || 50}%`);
    root.style.setProperty('--req-h', `${layout.reqH || 35}%`);
    initResizers.refresh();
  };
  initResizers.restore = (snap) => {
    Object.assign(layout, { side: snap.side, req: snap.req, reqH: snap.reqH });
    ls.set('apiman:layout', layout);
    setSideW(snap.side || 288, false);
    root.style.setProperty('--req-w', `${snap.req || 50}%`);
    root.style.setProperty('--req-h', `${snap.reqH || 35}%`);
    initResizers.refresh();
  };
  initResizers.paneSize = () => { const r = $('.req-col').getBoundingClientRect(); return stacked() ? r.height : r.width; };
  initResizers.splitTotal = () => { const r = $('.split').getBoundingClientRect(); return stacked() ? r.height : r.width; };
  initResizers.isStacked = stacked;
  // #6: auto-stack whenever side-by-side panes would be narrower than their content needs (text-size aware)
  const autoStack = () => {
    // Stack before any tab would be cut off: both panes' needs must fit side by side.
    const [a, b] = paneNeeds();
    const on = document.documentElement.dataset.layout !== 'stacked' && $('.work').clientWidth - 1 < a + b && !matchMedia('(max-width: 600px)').matches;
    if ((document.documentElement.dataset.autoStack === 'true') !== on) {
      if (on) document.documentElement.dataset.autoStack = 'true'; else delete document.documentElement.dataset.autoStack;
      if ($('#autoStackNote')) $('#autoStackNote').hidden = !on;
      setSplit((stacked() ? layout.reqH || 35 : layout.req || 50), false);
      refreshEditors(document);
    }
  };
  new ResizeObserver(() => requestAnimationFrame(autoStack)).observe($('.work'));
  window.addEventListener('resize', () => requestAnimationFrame(autoStack));
  requestAnimationFrame(autoStack);
  initResizers.autoStack = autoStack;
  initResizers.setSplit = (pct) => setSplit(pct);
  initResizers.sizes = () => ({ side: Number(side.dataset.now), split: Number(split.dataset.now) });
  initResizers.reset = () => { setSideW(288); layout.req = 50; layout.reqH = 35; ls.set('apiman:layout', layout); root.style.setProperty('--req-w', '50%'); root.style.setProperty('--req-h', '35%'); setSplit(stacked() ? 35 : 50); };
}
