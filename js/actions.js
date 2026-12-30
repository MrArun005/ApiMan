// Send and save.
import { $, $$ } from './dom.js';
import { toast, ui } from './ui.js';
import { saveOpen, state } from './state.js';
import { isFolder, locate, toItem } from './model.js';
import { execute } from './execute.js';
import { loadCol, refreshCollections, refreshEnvironments, saveCol, setActiveEnv } from './data.js';
import { cur, openItem, persistTabs } from './tabs.js';
import { labelWithFolder, newCollection, openCategory, pushHistory, renderSidebar, withCol } from './sidebar.js';
import { renderAll, renderResolved, renderTabs } from './editor.js';
import { renderResponse } from './response.js';
import { api, entryFolder, streamHooks } from './storage.js';
import { isWsUrl, wsConnect, wsDisconnect } from './ws.js';
import { ask, openDialog } from './dialog.js';

// =====================================================================================================
// Actions: send, save
// =====================================================================================================

export async function send() {
  const t = cur();
  if (!t) return;
  if (t.preview) { t.preview = false; persistTabs(); } // a request you sent keeps its tab (and its response)
  if (t.ws && t.ws.state !== 'closed') { wsDisconnect(t); return; }
  if (isWsUrl(t.ed.url)) { wsConnect(t); return; }
  if (t.ws) { t.ws = null; } // the URL is HTTP again
  if (t.sending && t.streamStop) { t.streamStop(); return; } // a stream is coming in: Stop keeps what arrived
  if (t.sending) {
    // Cancel: show it immediately; a late answer from the server is ignored below.
    t.sending.abort();
    t.sending = null;
    t.out = t.prevOut || { error: 'Request cancelled.', tests: [], logs: [], warnings: [] };
    if (t.prevOut) toast('Request cancelled. Showing the previous response.', 'muted');
    renderResponse();
    return;
  }
  const ctrl = new AbortController();
  t.sending = ctrl;
  t.prevOut = t.out && t.out.res ? t.out : null;
  t.out = null;
  renderResponse();
  const started = performance.now();
  const ticker = setInterval(() => { // elapsed time while waiting
    if (t.sending !== ctrl) { clearInterval(ticker); return; }
    if (cur() === t) $$('.elapsed').forEach((el) => { el.textContent = `${((performance.now() - started) / 1000).toFixed(1)} s`; });
  }, 100);
  let drawn = 0;
  streamHooks.set(ctrl.signal, {
    onData: (text) => {
      if (t.sending !== ctrl) return;
      t.live = text;
      if (cur() === t && performance.now() - drawn > 150) { drawn = performance.now(); renderResponse(); }
    },
    setStop: (fn) => { t.streamStop = fn; if (cur() === t) renderResponse(); },
  });
  const out = await execute({ ed: t.ed, cid: t.cid, itemId: t.itemId, signal: ctrl.signal, ask: (m, title = 'Review this script change') => ask({ title, message: m, ok: 'Allow', danger: true, pre: true, background: true }) }); // a script's question never covers a dialog you have open
  t.live = null; t.streamStop = null;
  if (t.sending !== ctrl) return; // superseded
  t.sending = null;
  t.out = out;
  persistTabs(); // the last response survives a reload
  if (out.tests.some((x) => x.passed === false)) t.respTab = 'rtests';
  else if (out.error && out.logs.some((l) => l.level === 'error')) t.respTab = 'rconsole';
  else if (t.respTab === 'rtests' || t.respTab === 'rconsole') t.respTab = 'rbody';
  pushHistory(t, out);
  if (cur() === t) { renderResponse(); renderResolved(); }
  if (state.view === 'environments') renderSidebar();
}

export async function save() {
  const t = cur();
  if (!t) return;
  if (!t.cid || !state.cols[t.cid] || !locate(state.cols[t.cid], t.itemId)) return saveAs();
  const loc = locate(state.cols[t.cid], t.itemId);
  const previous = loc.item;
  loc.list[loc.index] = toItem(t.ed, loc.item);
  try {
    await saveCol(t.cid);
  } catch (e) {
    // roll back, so a later unrelated save can't write these "unsaved" edits (a 409 already reloaded the doc)
    if (!e.message.includes('changed in another window') && loc.list[loc.index] !== previous) loc.list[loc.index] = previous;
    toast(`Couldn't save: ${e.message}`, 'err');
    return;
  }
  t.dirty = false;
  persistTabs();
  renderTabs();
  renderSidebar();
  $('#dirtyDot').hidden = true;
  toast('Saved');
}

export async function saveAs() {
  const t = cur();
  if (!state.colList.length) {
    if (!(await ask({ title: 'Create a collection first', message: 'Requests are saved inside collections, and you have none yet.', ok: 'Create collection' }))) return;
    await newCollection();
    if (!state.colList.length) return;
  }
  await Promise.all(state.colList.map((c) => withCol(c.id).catch(() => {})));
  const nameIn = ui.input({ value: t.ed.name, spellcheck: 'false' });
  const targets = [];
  for (const c of state.colList) {
    const col = state.cols[c.id];
    if (!col) continue;
    targets.push({ label: labelWithFolder(c), cid: c.id, folderId: null });
    const walk = (items, depth) => { for (const it of items) if (isFolder(it)) { targets.push({ label: `${'  '.repeat(depth)}${labelWithFolder(c)} / ${it.name}`, cid: c.id, folderId: it.id }); walk(it.item, depth + 1); } };
    walk(col.item, 1);
  }
  const sel = ui.select(targets.map((x, i) => [String(i), x.label]), { value: String(Math.max(0, targets.findIndex((x) => t.cid === x.cid && !x.folderId))) });
  openDialog({
    title: 'Save request',
    body: [ui.field('Name', nameIn), ui.field('Save to', sel)],
    buttons: [{ label: 'Save', primary: true, onClick: async () => {
      const target = targets[Number(sel.value)];
      t.ed.name = nameIn.value.trim() || t.ed.name;
      const col = state.cols[target.cid];
      const folder = target.folderId ? locate(col, target.folderId) : null;
      if (target.folderId && !folder) throw new Error('That folder no longer exists. Pick another place to save.');
      const list = folder ? folder.item.item : col.item;
      const item = toItem(t.ed);
      list.push(item);
      try { await saveCol(target.cid); } catch (e) {
        const i = list.indexOf(item); if (i !== -1) list.splice(i, 1); // no duplicate on retry
        throw e;
      }
      Object.assign(t, { cid: target.cid, itemId: item.id, dirty: false });
      state.open.add(target.cid);
      if (target.folderId) state.open.add(`${target.cid}:${target.folderId}`);
      saveOpen();
      persistTabs();
      renderAll();
      toast('Saved');
      return true;
    } }],
  });
  setTimeout(() => nameIn.select(), 30);
}

/** Save the response shown as an example of the saved request: Postman's examples, served by a mock server (Mock server… on
 *  the collection). The request goes with it as the example's original request. */
export async function saveExample() {
  const t = cur();
  const res = t && t.out && t.out.res;
  if (!res) return;
  if (!t.cid || !state.cols[t.cid] || !locate(state.cols[t.cid], t.itemId)) { toast('Save the request to a collection first: examples belong to a saved request.', 'warn'); return; }
  if (res.binary) { toast('Binary responses can\'t be saved as examples.', 'warn'); return; }
  const name = await ask({ title: 'Save as example', message: 'A mock server of this collection answers with it.', input: { value: `${res.status}${res.reason ? ` ${res.reason}` : ''}` }, ok: 'Save example' });
  if (!name) return;
  const loc = locate(state.cols[t.cid], t.itemId);
  const example = {
    name: name.trim(), originalRequest: toItem(t.ed).request, status: res.reason || '', code: res.status,
    // not kept: session cookies (they'd land in the collection file, and in git) and headers that describe this one
    // transfer or say who may read it (a mock server decides that itself)
    header: (res.headers || []).filter(([key]) => !/^(set-cookie|content-length|content-encoding|transfer-encoding|connection|keep-alive|date|vary)$|^access-control-/i.test(String(key)))
      .map(([key, value]) => ({ key: String(key), value: String(value) })), body: res.body || '',
  };
  loc.item.response = [...(loc.item.response || []), example];
  try { await saveCol(t.cid); } catch (e) { loc.item.response.pop(); toast(`Couldn't save: ${e.message}`, 'err'); return; }
  renderSidebar();
  toast(`Saved the example "${example.name}"`, 'ok');
}

/** Try the demo (backend/demo.py): start the made-up shop on this computer, add its collection, environment and
 *  Robot project, then open the first request with the environment picked, ready to Send. */
export async function tryDemo() {
  const r = await api('POST', '/api/demo');
  await Promise.all([refreshCollections(), refreshEnvironments()]);
  setActiveEnv(r.environmentId);
  const col = state.cols[r.collectionId] || await loadCol(r.collectionId);
  state.open.add(r.collectionId); saveOpen();
  const entry = state.colList.find((c) => c.id === r.collectionId);
  if (entry) openCategory(entryFolder(entry));
  const first = col.item.find(isFolder)?.item?.[0] || col.item[0];
  if (first) openItem(r.collectionId, first.id, { pin: true }); else renderSidebar();
  toast('Demo ready: press Send. Its Robot Framework tests are in Automation.', 'ok');
}
