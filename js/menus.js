// Popover menus and the "More tabs" folding of tab rows.
import { $, h, icon } from './dom.js';
import { cx } from './util.js';
import { ui } from './ui.js';

// ---------- menus ----------
export function showMenu(anchor, items) {
  const pop = $('#popover');
  const row = anchor.closest('.row');
  pop.setAttribute('role', 'menu');
  const name = anchor.getAttribute('aria-label') || (anchor.innerText || anchor.textContent).replace(/\s+/g, ' ').trim();
  if (name) pop.setAttribute('aria-label', name); else pop.removeAttribute('aria-label');
  pop.replaceChildren(...items.filter(Boolean).map((it) => (it === '-' ? h('div', { class: 'sep', role: 'separator' })
    : h('button', { type: 'button', class: cx('mi', it.danger && 'danger', it.current && 'on'), role: 'menuitem', 'aria-current': it.current ? 'true' : null, onclick: () => { hideMenu(); it.onClick(); } }, it.icon ? icon(it.icon) : null, it.label))));
  placePopover(pop, anchor);
  anchor.setAttribute('aria-expanded', 'true');
  showMenu.anchor = anchor;
  if (row) { row.classList.add('menu-open'); pop.dataset.row = '1'; showMenu.row = row; }
  const first = pop.querySelector('.mi.on') || pop.querySelector('button');
  if (first) first.focus();
}
/** Hide the tabs of a segmented row that don't fit (never the active one) and list them in a "More tabs" menu. */
export function fitTabs(seg) {
  if (!seg || !seg.isConnected) return;
  const btns = [...seg.children].filter((b) => b.matches('.tab, .seg-btn'));
  btns.forEach((b) => b.classList.remove('ovf'));
  let more = seg.nextElementSibling?.classList.contains('seg-more') ? seg.nextElementSibling : null;
  if (!seg.getClientRects().length || seg.scrollWidth <= seg.clientWidth + 1) { if (more) more.hidden = true; return; }
  if (!more) {
    const what = seg.getAttribute('role') === 'radiogroup' ? 'More options' : 'More tabs';
    more = ui.iconButton('dots', what, null, { size: 'small', cls: 'seg-more', 'aria-haspopup': 'menu', 'aria-expanded': 'false' });
    more.addEventListener('click', () => showMenu(more, btns.filter((b) => b.classList.contains('ovf') && !b.disabled && b.getAttribute('aria-disabled') !== 'true').map((b) => {
      const name = [...b.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join('').trim() || b.textContent.trim();
      const count = b.querySelector('.count:not(.dot)')?.textContent.trim();
      return { label: count ? `${name} (${count})` : name, onClick: () => { b.click(); requestAnimationFrame(() => requestAnimationFrame(() => b.focus())); } };
    })));
    seg.after(more);
  }
  more.hidden = false;
  const active = btns.find((b) => b.classList.contains('on'));
  for (let i = btns.length - 1; i >= 0 && seg.scrollWidth > seg.clientWidth + 1; i--) if (btns[i] !== active) btns[i].classList.add('ovf');
  const hidden = btns.filter((b) => b.classList.contains('ovf'));
  if (hidden.length === 1) { // maybe it fits where the More button sits
    more.hidden = true; hidden[0].classList.remove('ovf');
    if (seg.scrollWidth > seg.clientWidth + 1) { hidden[0].classList.add('ovf'); more.hidden = false; }
  }
  // a More menu holding only unavailable options (e.g. Preview for JSON) is noise: hide it
  if (btns.every((b) => !b.classList.contains('ovf') || b.disabled || b.getAttribute('aria-disabled') === 'true')) more.hidden = true;
}
export function placePopover(pop, anchor) {
  // A modal dialog is in the top layer: a popover opened from inside it must live in it too, or it opens underneath
  const host = anchor.closest('dialog[open]') || document.body;
  if (pop.parentElement !== host) host.append(pop);
  pop.hidden = false;
  const r = anchor.getBoundingClientRect();
  const pw = pop.offsetWidth, ph = pop.offsetHeight;
  pop.style.left = `${Math.max(8, Math.min(r.left, innerWidth - pw - 8))}px`;
  pop.style.top = `${r.bottom + ph + 8 > innerHeight ? Math.max(8, r.top - ph - 4) : r.bottom + 4}px`;
}
export function hideMenu(refocus = false) {
  $('#popover').hidden = true;
  if ($('#popover').parentElement !== document.body) document.body.append($('#popover')); // never left in a closed dialog
  if (showMenu.row) { showMenu.row.classList.remove('menu-open'); showMenu.row = null; }
  if (showMenu.anchor) {
    showMenu.anchor.setAttribute('aria-expanded', 'false');
    if (refocus && showMenu.anchor.isConnected) showMenu.anchor.focus({ preventScroll: true });
    showMenu.anchor = null;
  }
}
