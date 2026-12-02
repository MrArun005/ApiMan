// Tooltip: the name of an icon button or a rail button, drawn by the app (DESIGN.md → Tooltip) in place of the browser's
// own title bubble. One element for the whole app, in the top layer so it also shows over a dialog. A control keeps its
// aria-label; its title moves to data-tip the first time the pointer or the keyboard reaches it, so there is never both.
import { h } from './dom.js';

const WANTS = '.btn.icon, .rail-btn, [data-tip]';
let tip = null, timer = null, anchor = null, closedAt = 0;

function place() {
  const a = anchor.getBoundingClientRect(), t = tip.getBoundingClientRect(), gap = 8;
  const side = anchor.matches('.rail-btn') && innerWidth > 600; // the rail's open to the right of it
  let x = side ? a.right + gap : a.left + a.width / 2 - t.width / 2;
  let y = side ? a.top + a.height / 2 - t.height / 2 : a.bottom + gap;
  if (!side && y + t.height > innerHeight - 4) y = a.top - gap - t.height; // no room below: above
  x = Math.max(4, Math.min(x, innerWidth - t.width - 4));
  y = Math.max(4, Math.min(y, innerHeight - t.height - 4));
  tip.style.left = `${Math.round(x)}px`; tip.style.top = `${Math.round(y)}px`;
}

function hide() {
  clearTimeout(timer); timer = null;
  if (tip && anchor) { closedAt = Date.now(); if (tip.hidePopover && tip.matches(':popover-open')) tip.hidePopover(); tip.hidden = true; }
  anchor = null;
}

function show(el) {
  if (!el.isConnected || !el.dataset.tip) return;
  if (!tip) { tip = h('div', { class: 'tip', id: 'tip', role: 'tooltip', hidden: true }); if (tip.showPopover) tip.setAttribute('popover', 'manual'); document.body.append(tip); }
  anchor = el; tip.textContent = el.dataset.tip; tip.hidden = false;
  if (tip.showPopover) { try { if (tip.matches(':popover-open')) tip.hidePopover(); tip.showPopover(); } catch { /* shown in place */ } } // shown again: above a dialog opened since
  place();
}

function reach(el, now) {
  if (el.title) { el.dataset.tip = el.title; el.removeAttribute('title'); } // ours from here on
  if (!el.dataset.tip || el === anchor) return;
  hide();
  if (el.dataset.tip === (el.textContent || '').trim()) return; // it already says so
  const wait = now || Date.now() - closedAt < 300 ? 0 : 500;
  timer = setTimeout(() => show(el), wait);
}

export function initTooltips() {
  if (!window.matchMedia || matchMedia('(hover: none)').matches) return; // touch: a press is the action, the label is read by assistive tech
  document.addEventListener('pointerover', (e) => { const el = e.target.closest && e.target.closest(WANTS); if (el) reach(el, false); else if (anchor || timer) hide(); });
  document.addEventListener('focusin', (e) => { const el = e.target.closest && e.target.closest(WANTS); if (el && el.matches(':focus-visible')) reach(el, true); });
  document.addEventListener('focusout', hide);
  document.addEventListener('pointerdown', hide, true);
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' || e.key === 'Enter' || e.key === ' ') hide(); }, true); // used: its button may be redrawn
  document.addEventListener('click', hide, true);
  new MutationObserver(() => { if (anchor && !anchor.isConnected) hide(); }).observe(document.body, { childList: true, subtree: true });
  document.addEventListener('scroll', hide, true);
  window.addEventListener('blur', hide);
}
