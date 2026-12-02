// Request tabs: opening, closing, persisting and restoring them.
import { $, h, isPhone } from './dom.js';
import { debounce, uid } from './util.js';
import { toast } from './ui.js';
import { automationWin, ls, saveSettings, state } from './state.js';
import { applyAppearance } from './appearance.js';
import { blankBody, blankEd, edForStorage, fromItem, locate } from './model.js';
import { loadCol } from './data.js';
import { renderAll, renderTabs } from './editor.js';
import { wsDisconnect } from './ws.js';
import { save, saveAs } from './actions.js';
import { openDialog } from './dialog.js';
import { SECRET_HEADER } from './codegen.js';
import { showRequests } from './git-ui.js';

// =====================================================================================================
// Tabs
// =====================================================================================================
export function cur() { return state.tabs[state.active] || null; }

export function newTab(init) {
  const ed = (init && init.ed) || null;
  return {
    key: uid(), cid: null, itemId: null, ed: blankEd(), dirty: false, preview: false,
    // Scripts opens on Tests (the one most often written) unless the request only has a pre-request script
    out: null, sending: null, reqTab: 'params', respTab: 'rbody', bodyView: 'pretty', scriptKind: ed && ed.pre && !ed.test ? 'pre' : 'test', ...init,
  };
}
export function toggleSidebar() {
  state.settings.sideHidden = !state.settings.sideHidden;
  saveSettings();
  applyAppearance();
  toast(state.settings.sideHidden ? 'Sidebar hidden. Cmd/Ctrl+B shows it again.' : 'Sidebar shown');
}
/** Phones: the sidebar is a panel you open and close. Wider screens: always visible (no-op). */
export function setSide(open) {
  if (!isPhone()) return;
  $('.app').classList.toggle('side-open', open);
  $('#btnSide').setAttribute('aria-expanded', String(open));
  $('#btnSide').setAttribute('aria-label', open ? 'Hide sidebar' : 'Show sidebar');
}

export function openTab(tab) {
  showRequests();
  setSide(false);
  state.tabs.push(tab);
  state.active = state.tabs.length - 1;
  persistTabs();
  renderAll();
}

/** Open a saved request. Unless `pin`, it opens as the preview tab: the next request opened this way takes its place,
 *  so looking through a collection doesn't leave a tab per request. Editing, sending or double-clicking keeps it. */
export function openItem(cid, itemId, { pin = false } = {}) {
  const existing = state.tabs.findIndex((t) => t.cid === cid && t.itemId === itemId);
  if (existing !== -1) { if (pin) state.tabs[existing].preview = false; showRequests(); setSide(false); state.active = existing; persistTabs(); renderAll(); return; }
  const loc = locate(state.cols[cid], itemId);
  if (!loc) return;
  const tab = newTab({ cid, itemId, ed: fromItem(loc.item), preview: !pin });
  const reuse = pin ? -1 : state.tabs.findIndex((t) => t.preview && !t.dirty && !t.sending);
  if (reuse === -1) { openTab(tab); return; }
  showRequests(); setSide(false);
  state.tabs[reuse] = tab; state.active = reuse; persistTabs(); renderAll();
}

function askSaveBeforeClose(t) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (v) => { if (!done) { done = true; resolve(v); } };
    openDialog({
      title: 'Save changes?', confirm: true, cancel: false,
      body: h('p', { class: 'hint field' }, `"${t.ed.name}" has changes that aren't saved.`),
      buttons: [
        { label: "Don't save", danger: true, left: true, onClick: () => { finish('discard'); return true; } },
        { label: 'Cancel', onClick: () => { finish('cancel'); return true; } },
        { label: 'Save', primary: true, onClick: () => { finish('save'); return true; } },
      ],
      onClose: () => finish('cancel'),
      focus: '#dlgFoot .btn.primary',
    });
  });
}

export async function closeTab(i) {
  const t = state.tabs[i];
  if (t.ws) wsDisconnect(t);
  if (t.dirty) {
    const choice = await askSaveBeforeClose(t);
    if (choice === 'cancel') return;
    if (choice === 'save') {
      state.active = state.tabs.indexOf(t);
      renderAll();
      if (!t.cid) { await saveAs(); return; } // the save dialog takes over; the tab stays open
      await save();
      if (t.dirty) return; // saving failed
    }
  }
  i = state.tabs.indexOf(t);
  if (i === -1) return;
  if (t.sending) t.sending.abort();
  state.tabs.splice(i, 1);
  if (state.active >= state.tabs.length) state.active = state.tabs.length - 1;
  else if (i < state.active) state.active--;
  persistTabs();
  renderAll();
}

/** What survives a reload: only what the response pane shows. Never the request as sent (resolved tokens),
 *  variables or script logs; secret-looking and cookie headers are dropped. Session-only (gone when the browser tab closes). */
function minimalOut(out) {
  const r = out.res;
  const headers = (r.headers || []).filter(([k]) => !SECRET_HEADER.test(String(k)) && !/^set-cookie2?$/i.test(String(k)));
  return {
    res: { status: r.status, reason: r.reason, timeMs: r.timeMs, size: r.size, truncated: r.truncated, binary: r.binary, headers,
      body: r.binary ? undefined : r.body, bodyBase64: undefined },
    tests: (out.tests || []).map((x) => ({ name: x.name, passed: x.passed })), logs: [], warnings: [], restored: true,
  };
}
export function writeTabs() {
  if (automationWin.only) return; // the main window owns the tabs
  ls.set('apiman:tabs', {
    active: state.active,
    tabs: state.tabs.map((t) => (t.cid ? { cid: t.cid, itemId: t.itemId, ed: t.dirty ? edForStorage(t.ed) : null } : { ed: edForStorage(t.ed) })),
  });
  let budget = 2 * 1024 * 1024; // all kept responses together stay well inside the storage quota
  const outs = state.tabs.map((t) => {
    if (state.settings.history === false || !t.out || !t.out.res || t.out.res.binary) return null; // History off: nothing kept
    const json = JSON.stringify(minimalOut(t.out));
    if (json.length > 256 * 1024 || json.length > budget) return null;
    budget -= json.length;
    return JSON.parse(json);
  });
  try { sessionStorage.setItem('apiman:outs', JSON.stringify(outs)); } catch { /* private mode or quota: just not kept */ }
}
export const persistTabs = debounce(writeTabs, 300);

export async function restoreTabs() {
  const saved = ls.get('apiman:tabs', null);
  if (!saved || !Array.isArray(saved.tabs)) return;
  let outs = [];
  try { outs = JSON.parse(sessionStorage.getItem('apiman:outs') || '[]'); } catch { /* none */ }
  for (const [si, s] of saved.tabs.entries()) {
    s.out = outs[si] && outs[si].res ? outs[si] : null; // this browser tab's own last responses only
    try {
      if (s.cid) {
        if (!state.colList.some((c) => c.id === s.cid)) continue;
        if (!state.cols[s.cid]) await loadCol(s.cid);
        const loc = locate(state.cols[s.cid], s.itemId);
        if (!loc) continue;
        state.tabs.push(newTab({ cid: s.cid, itemId: s.itemId, ed: s.ed ? { ...blankEd(), ...s.ed, body: { ...blankBody(), ...s.ed.body } } : fromItem(loc.item), dirty: !!s.ed, out: s.out && s.out.res ? s.out : null }));
      } else if (s.ed) {
        const ed = { ...blankEd(), ...s.ed, body: { ...blankBody(), ...s.ed.body } };
        state.tabs.push(newTab({ ed, dirty: !!(ed.url || ed.headers.length || ed.body.mode !== 'none' || ed.pre || ed.test), out: s.out && s.out.res ? s.out : null }));
      }
    } catch { /* skip broken entries */ }
  }
  state.active = Math.min(Math.max(0, saved.active | 0), state.tabs.length - 1);
}

export function markDirty() {
  const t = cur();
  if (!t) return;
  let dirty = true;
  if (t.cid) { // compare with the saved request: undoing your edit clears the dot
    const loc = state.cols[t.cid] && locate(state.cols[t.cid], t.itemId);
    try { if (loc && JSON.stringify(edForStorage(t.ed)) === JSON.stringify(edForStorage(fromItem(loc.item)))) dirty = false; } catch { /* keep dirty */ }
  }
  if (dirty && t.preview) t.preview = false; // an edited request keeps its tab
  if (t.dirty !== dirty) { t.dirty = dirty; renderTabs(); }
  $('#dirtyDot').hidden = !dirty;
  persistTabs();
}
