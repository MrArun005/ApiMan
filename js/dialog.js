// The dialog (#dlg): opening, queueing, docking, closing; ask() prompts.
import { $, $$, cssScale } from './dom.js';
import { cx } from './util.js';
import { toast, ui } from './ui.js';
import { fitTabs } from './menus.js';
import { initResizers } from './resizers.js';

// =====================================================================================================
// Dialogs
// =====================================================================================================
const dialogQueue = [];
let dialogSeq = 0, closingSeq = null;
const dialogCloses = new Map(); // dialog number -> its onClose
/** Opens the dialog, or queues it if one is already open, so a background prompt never replaces your open dialog. */
/** A click on the dim area around a modal dialog closes it, like Esc. Only a click that both starts and ends outside
 *  the dialog's box counts (selecting text and letting go outside isn't a click away). keep(): true leaves it open. */
export function closeOnClickAway(dlg, keep = () => false) {
  let startedOutside = false;
  const outside = (e) => { const r = dlg.getBoundingClientRect(); return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom; };
  dlg.addEventListener('pointerdown', (e) => { startedOutside = e.target === dlg && outside(e); });
  dlg.addEventListener('click', (e) => {
    const away = startedOutside && e.target === dlg && outside(e);
    startedOutside = false;
    if (!away || !dlg.open || keep()) return;
    dlg.dispatchEvent(new Event('cancel', { cancelable: true })) && dlg.close();
  });
}

export function openDialog(opts) {
  if ($('#dlg').open) { dialogQueue.push(opts); return; }
  renderDialog(opts);
}
/** Wires #dlg once at start: which dialog a close belongs to, what closing does, Enter never submitting. */
export function initDialog() {
  // The close event fires a moment after close(); remember WHICH dialog was closing, so a dialog
  // opened in between never receives the previous one's close (and never gets cancelled by it).
  const dlgEl = $('#dlg');
  const nativeClose = dlgEl.close.bind(dlgEl);
  dlgEl.close = (...a) => { closingSeq = dialogSeq; nativeClose(...a); };
  dlgEl.addEventListener('cancel', (e) => { if (dlgEl.dataset.locked) { e.preventDefault(); return; } closingSeq = dialogSeq; });
  dlgEl.addEventListener('submit', (e) => { if (e.submitter && e.submitter.value === 'cancel') closingSeq = dialogSeq; });
  $('#dlg').addEventListener('close', () => {
    if ($('#dlg').dataset.reshowing) { delete $('#dlg').dataset.reshowing; return; } // switching between docked and overlay, not closing (the event fires later)
    document.documentElement.classList.remove('drawer-open', 'drawer-over'); // the app takes the full width again
    $('#dlg').classList.remove('docked');
    requestAnimationFrame(() => initResizers.refresh && initResizers.refresh());
    requestAnimationFrame(() => requestAnimationFrame(() => fitTabs.resp && fitTabs.resp()));
    const seq = closingSeq ?? dialogSeq;
    closingSeq = null;
    const cb = dialogCloses.get(seq);
    dialogCloses.delete(seq);
    if (cb) cb();
    if (dialogQueue.length) setTimeout(() => { if (!$('#dlg').open && dialogQueue.length) renderDialog(dialogQueue.shift()); }, 0);
  });
  // Enter inside a dialog field must not submit (and close) the dialog; only the ✕ button closes it.
  $('#dlg form').addEventListener('submit', (e) => { if (!e.submitter || e.submitter.value !== 'cancel') e.preventDefault(); });
  // Clicking away closes a dialog like Cancel, unless something was typed in it (a stray click never loses an edit),
  // it can't be closed (Automation's own window), or it's the docked Settings drawer (not modal: the app stays usable)
  // edited: typing, a changed choice, a key pressed in a code editor, or a button that changes something (Remove,
  // a theme…); switching tabs, opening menus and buttons marked data-pure (Copy) don't count
  const dirty = () => { dlgEl.dataset.dirty = '1'; };
  dlgEl.addEventListener('input', dirty);
  dlgEl.addEventListener('change', dirty);
  $('#dlgBody').addEventListener('keydown', (e) => { if (e.key.length === 1 || /^(Backspace|Delete|Enter|Tab)$/.test(e.key)) { if (e.target.closest('.CodeMirror, input, textarea')) dirty(); } });
  $('#dlgBody').addEventListener('click', (e) => {
    const b = e.target.closest('button');
    if (b && !b.closest('[role="tablist"]') && !b.matches('[role="tab"], .seg-more, [aria-haspopup], [data-pure]')) dirty();
  });
  closeOnClickAway(dlgEl, () => {
    if (dlgEl.dataset.locked || dlgEl.classList.contains('docked')) return true;
    if (dlgEl.dataset.dirty) { toast('You have unsaved changes here: save them, or choose Cancel.', 'warn'); return true; }
    return false;
  });
}
/** Settings docks beside the app only while the app keeps at least 1000px; otherwise it overlays. */
function canDock() { const side = $('.side')?.offsetWidth || 0; return innerWidth > 900 && innerWidth - 360 >= side + 2 * 320 * cssScale() + 16; } // panes stay side by side
export function updateDock() {
  const dlg = $('#dlg');
  if (!dlg.open || !dlg.classList.contains('drawer')) return;
  const docked = canDock();
  if (docked === dlg.classList.contains('docked')) return;
  const focused = document.activeElement;
  dlg.dataset.reshowing = '1'; dlg.close(); // re-open in the right mode; the draft stays (the close listener clears the flag)
  dlg.classList.toggle('docked', docked);
  document.documentElement.classList.toggle('drawer-open', docked);
  if (docked) dlg.show(); else dlg.showModal();
  if (focused && dlg.contains(focused)) focused.focus({ preventScroll: true });
}
function renderDialog({ title, body, buttons = [], wide = false, full = false, page = false, confirm = false, tall = false, drawer = false, cancel = 'Cancel', closable = true, onClose, focus, onOpen }) {
  const dlg = $('#dlg');
  $('.dlg-head .btn.icon').hidden = !closable; // closable: false = a whole window (Automation's), no ✕ and no Esc
  dlg.dataset.locked = closable ? '' : '1';
  dlg.dataset.dirty = ''; // nothing typed yet: a click away closes it
  dlg.classList.toggle('wide', wide);
  dlg.classList.toggle('full', full);
  dlg.classList.toggle('page', full && page); // the whole window, no scrim or frame (Automation's own window)
  dlg.classList.toggle('confirm', confirm);
  $('#dlgBody').classList.toggle('tall', tall); // dialogs with tabs keep one height, so nothing jumps under the cursor
  $('#dlg').classList.toggle('drawer', drawer); // docked at the side: the app shrinks beside it, so previews stay visible
  const docked = drawer && canDock(); // the app keeps a representative width beside it
  document.documentElement.classList.toggle('drawer-open', docked);
  dlg.classList.toggle('docked', docked);
  // Every dialog gets the same footer: [destructive/left actions]  ...  Cancel  Primary
  if (cancel && !buttons.some((b) => b.label === 'Cancel')) {
    const at = buttons.findIndex((b) => b.primary || b.solid);
    buttons = [...buttons];
    buttons.splice(at === -1 ? buttons.length : at, 0, { label: cancel, onClick: () => true });
  }
  $('#dlgTitle').textContent = title;
  $('#dlgBody').replaceChildren(...[body].flat().filter((x) => x != null && x !== false));
  linkLabels($('#dlgBody'));
  // Dialog footer: the one place primary buttons live (DESIGN.md §3, Buttons)
  $('#dlgFoot').replaceChildren(...buttons.map((b) => ui.button({
    label: b.label, variant: cx(b.primary && 'primary', b.danger && 'danger', b.solid && 'solid'), cls: b.left ? 'push-left' : '',
    onClick: async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      const mine = dialogSeq;
      try { if (await b.onClick() && dialogSeq === mine && dlg.open) dlg.close(); } catch (err) { toast(err.message, 'err'); } finally { btn.disabled = false; }
    },
  })));
  dialogSeq += 1;
  dialogCloses.set(dialogSeq, onClose || null);
  if (!dlg.open) { if (dlg.classList.contains('docked')) dlg.show(); else dlg.showModal(); } // docked: the app stays usable beside it
  if (onOpen) onOpen(); // before focus: it may enable/disable buttons
  requestAnimationFrame(() => $$('#dlgBody .seg').forEach((sg) => fitTabs(sg)));
  // Start on the first field, not on the close button (or on what the dialog asks for).
  const first = [...$('#dlgBody').querySelectorAll('input:not([type=checkbox]):not([type=file]):not([type=range]):not([type=color]):not([disabled]):not([readonly]), select, textarea')].find((el) => el.getClientRects().length); // first visible field
  if (focus) ($(focus) || dlg).focus();
  else if (first) first.focus();
  else ($('#dlgFoot .btn.primary') || $('#dlgFoot .btn:last-child') || dlg).focus();
  // Never leave focus on the page behind: fall back to the first visible control in the dialog.
  if (!dlg.contains(document.activeElement)) [...dlg.querySelectorAll('button, input, select, textarea, [tabindex="0"]')].find((el) => el.getClientRects().length && !el.disabled)?.focus();
}
export function closeDialog() { $('#dlg').close(); }

/** Themed replacement for prompt()/confirm(): resolves to the entered text / true, or null / false when cancelled. */
export function ask({ title, message, input, ok = 'OK', cancel = 'Cancel', danger = false, pre = false }) {
  return new Promise((resolve) => {
    let settled = false;
    const settle = (v) => { if (!settled) { settled = true; resolve(v); } };
    const field = input ? ui.input({ value: input.value || '', placeholder: input.placeholder || '', spellcheck: 'false', autocomplete: 'off' }) : null;
    const submit = () => {
      if (field && !field.value.trim()) { field.focus(); return false; }
      settle(field ? field.value.trim() : true);
      return true;
    };
    if (field) field.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); if (submit()) closeDialog(); } });
    openDialog({
      title,
      body: [
        message ? ui.hint(message, { class: cx('hint', pre && 'pre-line') }) : null,
        field ? ui.field(input.label, field) : null,
      ],
      confirm: true,
      cancel: false, // the footer below already has it
      buttons: [
        { label: cancel, onClick: () => { settle(field ? null : false); return true; } },
        { label: ok, primary: !danger, danger, solid: danger, onClick: submit },
      ],
      onClose: () => settle(field ? null : false),
      // Enter never confirms something destructive: focus Cancel for danger prompts
      focus: field ? null : (danger ? '#dlgFoot .btn:first-child' : '#dlgFoot .btn:last-child'),
      onOpen: () => { if (field) field.select(); },
    });
  });
}

/** Ties every .field label to its control, so clicking the label works and screen readers name the control. */
let labelSeq = 0;
export function linkLabels(root) {
  for (const lab of $$('.field > label:not([for])', root)) {
    const ctl = lab.parentElement.querySelector('input:not([type=checkbox]):not([type=file]), select, textarea');
    if (!ctl) continue;
    if (!ctl.id) ctl.id = `fld-${++labelSeq}`;
    lab.htmlFor = ctl.id;
  }
}

/** Tabs inside a dialog: Segmented tabs in the dialog's tab slot. */
export function dlgTabs(defs, onChange) { return ui.tabs(defs, onChange, { cls: 'dlg-tabs' }); }
