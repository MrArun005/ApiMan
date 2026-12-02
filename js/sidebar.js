// The sidebar: collections, environments and history trees, their menus and tree actions.
import { $, $$, download, h, icon } from './dom.js';
import { SCHEMA_V21, cx, uid } from './util.js';
import { toast, ui } from './ui.js';
import { GLOBALS_ID, backend, ls, saveOpen, state } from './state.js';
import { entryFolder } from './storage.js';
import {
  blankBody, blankEd, countRequests, eachRequest, edForStorage, isFolder, itemMethod, locate, toItem, urlIn
} from './model.js';
import { loadCol, refreshCollections, saveCol, setActiveEnv } from './data.js';
import { cur, newTab, openItem, openTab, persistTabs } from './tabs.js';
import { showMenu } from './menus.js';
import { renderAll } from './editor.js';
import { ask } from './dialog.js';
import { deleteEnvironment, duplicateEnvironment, editContainer, editEnvironment } from './doc-dialogs.js';
import { openImport } from './importer.js';
import { openRunner } from './runner.js';
import { canConvertEnv, convertDoc, exportDoc, gitLayoutAvailable, isV3 } from './git-layout.js';
import { mockState, mocksAvailable, openMock } from './mock-ui.js';
import { openDocs } from './docs-ui.js';

// =====================================================================================================
// Rendering: sidebar
// =====================================================================================================
export function renderSidebar() {
  $$('.side .seg-btn').forEach((b) => { const on = b.dataset.view === state.view; b.classList.toggle('on', on); b.setAttribute('aria-selected', on); });
  $('#search').placeholder = state.view === 'history' ? 'Filter history' : state.view === 'environments' ? 'Filter environments' : 'Filter';
  const body = $('#sideBody');
  body.setAttribute('role', state.view === 'collections' || (state.view === 'environments' && envsAsTree()) ? 'tree' : 'list');
  body.setAttribute('aria-label', { collections: 'Collections', environments: 'Environments', history: 'History' }[state.view]);
  if (state.view === 'environments') body.replaceChildren(...renderEnvList());
  else if (state.view === 'history') body.replaceChildren(...renderHistoryList());
  else body.replaceChildren(...renderCollectionTree());
  // Roving tabindex: the tree is ONE tab stop; arrows move inside it. Row action buttons are reached with the menu key.
  const rows = $$('.row', body);
  rows.forEach((r) => { r.tabIndex = -1; $$('button', r).forEach((b) => { b.tabIndex = -1; }); });
  const want = state.refocus || state.focusKey;
  const current = (want && rows.find((r) => r.dataset.key === want)) || rows.find((r) => r.classList.contains('on')) || rows[0];
  if (current) current.tabIndex = 0;
  if (state.refocus && current) current.focus();
  state.refocus = null;
}
// 20px = caret + gap, so children sit under their parent's name. Deep folder trees stop indenting at 40% of the sidebar, so a
// name always keeps room to be read (its level is still in aria-level, its path in the title).
const indent = (depth) => `padding-left: calc(10px + min(${depth} * 20px, 40%))`;

function rowActs(...btns) { return h('span', { class: 'acts' }, ...btns); }
/** Tree row action: an icon Button whose click doesn't also open the row. */
function iconBtn(name, title, onclick) { return ui.iconButton(name, title, onclick, { size: 'small', stop: true }); }
function countMatches(items) { let n = 0; eachRequest(items, (it) => { if (matches(it)) n++; }); return n; }
/** The filter text, highlighted inside a name (built as DOM nodes, never HTML). */
function markMatch(text) {
  const f = state.filter;
  const i = f ? String(text).toLowerCase().indexOf(f) : -1;
  if (i === -1) return [String(text)];
  return [String(text).slice(0, i), h('mark', null, String(text).slice(i, i + f.length)), String(text).slice(i + f.length)];
}
const matches = (it) => {
  const f = state.filter;
  if (!f) return true;
  if (String(it.name ?? '').toLowerCase().includes(f)) return true;
  return urlIn(it.request && it.request.url).raw.toLowerCase().includes(f);
};

// ---------- categories: the data folder's own folders, one TreeRow per level ----------
/** List entries ({ id, name, folder }) as a tree of folders: { path, name, dirs: Map, items, total }. */
function categoryTree(list) {
  const root = { path: '', name: '', dirs: new Map(), items: [], total: 0 };
  for (const e of list) {
    let node = root;
    node.total++;
    for (const seg of entryFolder(e).split('/').filter(Boolean)) {
      if (!node.dirs.has(seg)) node.dirs.set(seg, { path: node.path ? `${node.path}/${seg}` : seg, name: seg, dirs: new Map(), items: [], total: 0 });
      node = node.dirs.get(seg);
      node.total++;
    }
    node.items.push(e);
  }
  return root;
}
/** A folder's own entries first (by name), then its sub-folders, each a collapsible category row (state.open "dir:<path>").
 *  While filtering every category is open, and one is shown when its name or anything inside it matches. */
function categoryNodes(node, depth, force, { entry, add, menu }) {
  const byName = (a, b) => a.name.localeCompare(b.name);
  const nodes = [];
  for (const e of [...node.items].sort(byName)) nodes.push(...entry(e, depth, force));
  for (const d of [...node.dirs.values()].sort(byName)) {
    const key = `dir:${d.path}`;
    const hit = !!state.filter && d.name.toLowerCase().includes(state.filter);
    const open = state.filter ? true : state.open.has(key);
    const kids = open ? categoryNodes(d, depth + 1, force || hit, { entry, add, menu }) : [];
    if (state.filter && !kids.length && !hit && !force) continue;
    const toggle = () => { state.refocus = `d:${d.path}`; toggleOpen(key); renderSidebar(); };
    nodes.push(h('div', {
      class: 'row', style: indent(depth), tabindex: '0', role: 'treeitem', 'aria-level': String(depth + 1), 'aria-expanded': String(open),
      'data-key': `d:${d.path}`, title: d.path, onclick: toggle, onkeydown: (e) => { if (e.key === 'Enter') toggle(); },
    },
      h('span', { class: `caret ${open ? 'open' : ''}` }, icon('chevron')),
      h('span', { class: 'folder-ico' }, icon('folder')),
      h('span', { class: 'name' }, ...markMatch(d.name)),
      h('span', { class: 'sub' }, String(d.total)),
      rowActs(
        iconBtn('plus', add.label, () => add.onClick(d.path)),
        iconBtn('dots', 'More actions', (e) => menu(e.currentTarget, d.path)))), ...kids);
  }
  return nodes;
}
/** Opens the category rows down to a folder, so what was just made or revealed there is in view. */
export function openCategory(folder) {
  const segs = String(folder || '').split('/').filter(Boolean);
  segs.forEach((_, i) => state.open.add(`dir:${segs.slice(0, i + 1).join('/')}`));
  saveOpen();
}
/** "payments / Staging": a collection or environment name with its folder in front when it isn't at the top. */
export const labelWithFolder = (e) => (entryFolder(e) ? `${entryFolder(e)} / ${e.name}` : e.name);
/** The folder a listed collection or environment is in ("" when unknown). */
export const folderOf = (list, id) => { const e = list.find((x) => x.id === id); return e ? entryFolder(e) : ''; };
/** "payments/v2/Refunds.json" -> "Refunds.json" (download names can't hold a "/"). */
const baseName = (id) => String(id).split('/').pop();

function renderCollectionTree() {
  if (!state.colList.length) {
    return [ui.empty(
      h('p', null, 'No collections yet.'),
      h('p', null, 'Create one to save requests, or import an export from Postman.'),
      ui.actions(ui.button({ label: 'New collection', size: 'small', onClick: () => newCollection() }), ui.button({ label: 'Import', size: 'small', onClick: () => openImport() })))];
  }
  const t = cur();
  const out = categoryNodes(categoryTree(state.colList), 0, false, {
    entry: collectionNodes,
    add: { label: 'New collection here', onClick: (path) => newCollection(path) },
    menu: (anchor, path) => showMenu(anchor, [
      { label: 'New collection here', onClick: () => newCollection(path) },
      { label: 'Import here', onClick: () => openImport('file', path) },
    ]),
  });
  if (!out.length) out.push(ui.empty(h('p', null, `Nothing matches "${state.filter}".`)));
  return out;
  function collectionNodes(c, depth, force) {
    const col = state.cols[c.id];
    const open = state.filter ? true : state.open.has(c.id);
    const kids = open && col ? itemsNodes(c.id, col.item, depth + 1) : [];
    if (state.filter && !kids.length && !force && !c.name.toLowerCase().includes(state.filter)) return [];
    return [h('div', {
      class: 'row collection', style: indent(depth), tabindex: '0', title: c.id, role: 'treeitem', 'aria-level': String(depth + 1), 'aria-expanded': String(open), 'data-key': `c:${c.id}`,
      onclick: () => toggleCollection(c.id), onkeydown: (e) => { if (e.key === 'Enter') toggleCollection(c.id); },
    },
      h('span', { class: `caret ${open ? 'open' : ''}` }, icon('chevron')),
      h('span', { class: 'name' }, c.name),
      col && state.filter ? h('span', { class: 'sub' }, `${countMatches(col.item)} / ${countRequests(col.item)}`) : null, // matches while filtering
      rowActs(
        iconBtn('plus', 'Add request', () => addRequest(c.id, null)),
        iconBtn('dots', 'More actions', (e) => collectionMenu(e.currentTarget, c.id)))), ...kids];
  }
  function itemsNodes(cid, items, depth) {
    const nodes = [];
    for (const it of items) {
      if (isFolder(it)) {
        const key = `${cid}:${it.id}`;
        const fopen = state.filter ? true : state.open.has(key);
        const kids = fopen ? itemsNodes(cid, it.item, depth + 1) : [];
        if (state.filter && !kids.length && !matches(it)) continue;
        nodes.push(h('div', {
          class: 'row', style: indent(depth), tabindex: '0', role: 'treeitem', 'aria-level': String(depth + 1), 'aria-expanded': String(fopen), 'data-key': `f:${key}`,
          onclick: () => { toggleOpen(key); renderSidebar(); }, onkeydown: (e) => { if (e.key === 'Enter') { state.refocus = `f:${key}`; toggleOpen(key); renderSidebar(); } },
        },
          h('span', { class: `caret ${fopen ? 'open' : ''}` }, icon('chevron')),
          h('span', { class: 'folder-ico' }, icon('folder')),
          h('span', { class: 'name' }, it.name || 'Folder'),
          rowActs(
            iconBtn('plus', 'Add request', () => addRequest(cid, it.id)),
            iconBtn('dots', 'More actions', (e) => folderMenu(e.currentTarget, cid, it.id)))));
        nodes.push(...kids);
      } else {
        if (!matches(it)) continue;
        const m = itemMethod(it);
        const active = t && t.cid === cid && t.itemId === it.id;
        nodes.push(h('div', {
          class: cx('row', active && 'on'), style: indent(depth), tabindex: '0', role: 'treeitem', 'aria-level': String(depth + 1),
          'aria-selected': String(!!active), 'data-key': `r:${cid}:${it.id}`,
          onclick: () => openItem(cid, it.id), ondblclick: () => openItem(cid, it.id, { pin: true }), onkeydown: (e) => { if (e.key === 'Enter') openItem(cid, it.id); },
        },
          ui.method(m),
          h('span', { class: 'name' }, ...markMatch(it.name || 'Untitled')),
          rowActs(iconBtn('dots', 'More actions', (e) => requestMenu(e.currentTarget, cid, it.id)))));
      }
    }
    return nodes;
  }
}

function toggleOpen(key) { state.open.has(key) ? state.open.delete(key) : state.open.add(key); saveOpen(); }
export async function toggleCollection(id) {
  toggleOpen(id);
  if (!state.cols[id]) { try { await loadCol(id); } catch (e) { toast(e.message, 'err'); } }
  renderSidebar();
}

/** Environments in folders show as a tree (category rows); all at the top, as a plain list. */
const envsAsTree = () => state.envList.some((e) => entryFolder(e));
function renderEnvList() {
  const f = state.filter;
  const rows = [h('div', { class: 'side-section' }, 'Environments')];
  const g = state.envs[GLOBALS_ID];
  const tree = envsAsTree();
  const role = tree ? 'treeitem' : 'button';
  const level = tree ? { 'aria-level': '1' } : {};
  if (!f || 'globals'.includes(f)) {
    rows.push(h('div', { class: 'row', tabindex: '0', role, ...level, 'data-key': 'e:globals', onclick: () => editEnvironment(GLOBALS_ID), onkeydown: (e) => { if (e.key === 'Enter') editEnvironment(GLOBALS_ID); } },
      h('span', { class: 'caret' }),
      h('span', { class: 'name' }, 'Globals'),
      h('span', { class: 'sub' }, `${g ? g.values.length : 0} vars`)));
  }
  const envRow = (e, depth, force) => {
    if (f && !force && !e.name.toLowerCase().includes(f)) return [];
    const doc = state.envs[e.id];
    const active = e.id === state.activeEnv;
    return [h('div', { class: cx('row', active && 'on'), style: indent(depth), tabindex: '0', role, ...(tree ? { 'aria-level': String(depth + 1) } : {}), 'data-key': `e:${e.id}`, title: e.id, 'aria-label': `${e.name}${active ? ' (active)' : ''}`, onclick: () => editEnvironment(e.id), onkeydown: (ev) => { if (ev.key === 'Enter') editEnvironment(e.id); } },
      h('span', { class: 'caret' }, ui.dot({ tone: active ? 'ok' : '', label: active ? 'Active' : null })),
      h('span', { class: 'name' }, e.name),
      h('span', { class: 'sub' }, `${doc ? doc.values.length : 0} vars`),
      rowActs(iconBtn('dots', 'More actions', (ev) => envMenu(ev.currentTarget, e.id))))];
  };
  rows.push(...categoryNodes(categoryTree(state.envList), 0, false, {
    entry: envRow,
    add: { label: 'New environment here', onClick: (path) => editEnvironment(null, path) },
    menu: (anchor, path) => showMenu(anchor, [
      { label: 'New environment here', onClick: () => editEnvironment(null, path) },
      { label: 'Import here', onClick: () => openImport('file', path) },
    ]),
  }));
  if (!state.envList.length) {
    rows.push(ui.empty(h('p', null, 'Environments hold values that change between setups, like baseUrl and token for local, staging and production.')));
  }
  return rows;
}

function renderHistoryList() {
  if (!state.settings.history) return [ui.empty(h('p', null, 'History is turned off in Settings.'))];
  const f = state.filter;
  const list = state.history.filter((e) => !f || `${e.method} ${e.url} ${e.name}`.toLowerCase().includes(f));
  const out = [h('div', { class: 'side-section' }, f ? `${list.length} of ${state.history.length} requests` : `${state.history.length} requests`,
    state.history.length ? ui.button({ label: 'Clear', variant: 'ghost', size: 'small', onClick: clearHistory }) : null)];
  if (!list.length) out.push(ui.empty(h('p', null, state.history.length ? 'Nothing matches.' : 'Requests you send appear here.')));
  let day = '';
  for (const e of list) {
    const d = new Date(e.at).toDateString();
    if (d !== day) {
      day = d;
      const label = d === new Date().toDateString() ? 'Today' : d === new Date(Date.now() - 864e5).toDateString() ? 'Yesterday' : new Date(e.at).toLocaleDateString();
      if (label !== 'Today' || out.length > 1) out.push(h('div', { class: 'side-section' }, label)); // today's requests need no heading under the count above them
    }
    out.push(historyRow(e));
  }
  return out;
}

/** One history entry: method, path (the base URL is the same everywhere, so it's left out), time, status. */
export function historyRow(e) {
  const url = e.url || '';
  const path = url.replace(/^\s*{{[^{}]+}}/, '').replace(/^[a-z][\w+.-]*:\/\//i, '') || url || e.name; // a {{baseUrl}} is dropped, a literal host is kept
  const mins = Math.round((Date.now() - e.at) / 60000);
  const time = mins < 1 ? 'now' : mins < 60 ? `${mins}m` : mins < 1440 ? `${Math.floor(mins / 60)}h` : new Date(e.at).toLocaleDateString([], { month: 'short', day: 'numeric' });
  return h('div', {
    class: 'row', tabindex: '0', role: 'button', 'data-key': `h:${e.id}`, title: `${e.method} ${url}\n${new Date(e.at).toLocaleString()}`,
    onclick: () => openFromHistory(e), onkeydown: (ev) => { if (ev.key === 'Enter') openFromHistory(e); },
  },
    ui.method(e.method),
    h('span', { class: 'name' }, path),
    h('span', { class: 'time' }, time),
    ui.status(e.status, { small: true }));
}

function openFromHistory(e) {
  const ed = { ...blankEd(), ...e.ed, body: { ...blankBody(), ...(e.ed && e.ed.body) } };
  openTab(newTab({ ed }));
}
async function clearHistory() {
  if (!(await ask({ title: 'Clear history?', message: `This removes all ${state.history.length} requests from your history.`, ok: 'Clear history', danger: true }))) return;
  state.history = [];
  ls.set('apiman:history', []);
  renderSidebar();
}
export function pushHistory(tab, out) {
  if (!state.settings.history) return;
  state.history.unshift({
    id: uid(), at: Date.now(), method: tab.ed.method, url: tab.ed.url, name: tab.ed.name,
    status: out.res && !out.error ? out.res.status : 0, timeMs: out.res ? out.res.timeMs : 0, ed: edForStorage(tab.ed),
  });
  state.history = state.history.slice(0, 200);
  if (!ls.set('apiman:history', state.history)) { state.history = state.history.slice(0, 50); ls.set('apiman:history', state.history); }
  if (state.view === 'history') renderSidebar();
}

function collectionMenu(anchor, cid) {
  const name = (state.colList.find((c) => c.id === cid) || {}).name;
  showMenu(anchor, [
    { label: 'Add request', onClick: () => addRequest(cid, null) },
    { label: 'Add folder', onClick: () => addFolder(cid, null) },
    { label: 'Settings: auth, variables, scripts', onClick: () => editContainer(cid, null) },
    { label: 'Run collection', onClick: () => openRunner(cid, null) },
    mocksAvailable() ? { label: mockState.has(cid) ? `Mock server (running on :${mockState.get(cid).port})…` : 'Mock server…', onClick: () => openMock(cid).catch((e) => toast(e.message, 'err')) } : null,
    '-',
    { label: 'Docs (HTML page)…', onClick: () => openDocs(cid).catch((e) => toast(e.message, 'err')) },
    { label: 'Export (Postman v2.1)', onClick: () => (gitLayoutAvailable() ? exportDoc('collections', cid, name) : exportCollection(cid)) },
    gitLayoutAvailable() ? { label: isV3('collections', cid) ? 'Convert to a JSON file' : 'Convert to the git layout (YAML)', onClick: () => convertDoc('collections', cid, name).then((r) => r && renderAll()) } : null,
    { label: 'Duplicate', onClick: () => duplicateCollection(cid) },
    { label: 'Delete', danger: true, onClick: () => deleteCollection(cid, name) },
  ]);
}
function folderMenu(anchor, cid, id) {
  showMenu(anchor, [
    { label: 'Add request', onClick: () => addRequest(cid, id) },
    { label: 'Add folder', onClick: () => addFolder(cid, id) },
    { label: 'Settings: auth, scripts', onClick: () => editContainer(cid, id) },
    { label: 'Run folder', onClick: () => openRunner(cid, id) },
    { label: 'Rename', onClick: () => renameItem(cid, id) },
    '-',
    { label: 'Delete', danger: true, onClick: () => deleteItem(cid, id) },
  ]);
}
function requestMenu(anchor, cid, id) {
  showMenu(anchor, [
    { label: 'Open', onClick: () => openItem(cid, id, { pin: true }) },
    { label: 'Duplicate', onClick: () => duplicateItem(cid, id) },
    { label: 'Rename', onClick: () => renameItem(cid, id) },
    '-',
    { label: 'Delete', danger: true, onClick: () => deleteItem(cid, id) },
  ]);
}
function envMenu(anchor, id) {
  showMenu(anchor, [
    { label: id === state.activeEnv ? 'Deactivate' : 'Set as active', onClick: () => { setActiveEnv(id === state.activeEnv ? '' : id); renderSidebar(); } },
    { label: 'Edit', onClick: () => editEnvironment(id) },
    { label: 'Duplicate', onClick: () => duplicateEnvironment(id) },
    { label: 'Export', onClick: () => (gitLayoutAvailable() ? exportDoc('environments', id, baseName(id)) : download(baseName(id), JSON.stringify(state.envs[id], null, 2))) },
    gitLayoutAvailable() && canConvertEnv(id) ? { label: isV3('environments', id) ? 'Convert to a JSON file' : 'Convert to the git layout (YAML)', onClick: () => convertDoc('environments', id, state.envs[id]?.name || baseName(id)).then((r) => r && renderAll()) } : null,
    '-',
    { label: 'Delete', danger: true, onClick: () => deleteEnvironment(id) },
  ]);
}

// ---------- tree actions ----------
export async function withCol(cid) { return state.cols[cid] || loadCol(cid); }

async function addRequest(cid, folderId) {
  const col = await withCol(cid);
  const list = folderId ? locate(col, folderId).item.item : col.item;
  const item = toItem(blankEd());
  item.name = 'New request';
  list.push(item);
  await saveCol(cid);
  state.open.add(cid);
  if (folderId) state.open.add(`${cid}:${folderId}`);
  saveOpen();
  openItem(cid, item.id, { pin: true });
  setTimeout(() => { $('#reqName').focus(); $('#reqName').select(); }, 30);
}

async function addFolder(cid, parentId) {
  const name = await ask({ title: 'New folder', input: { label: 'Folder name', placeholder: 'e.g. Orders' }, ok: 'Create folder' });
  if (!name) return;
  const col = await withCol(cid);
  const list = parentId ? locate(col, parentId).item.item : col.item;
  const folder = { id: uid(), name, item: [] };
  list.push(folder);
  await saveCol(cid);
  state.open.add(cid);
  state.open.add(`${cid}:${folder.id}`);
  if (parentId) state.open.add(`${cid}:${parentId}`);
  saveOpen();
  renderSidebar();
}

async function renameItem(cid, id) {
  const loc = locate(state.cols[cid], id);
  const name = await ask({ title: `Rename ${isFolder(loc.item) ? 'folder' : 'request'}`, input: { label: 'Name', value: loc.item.name || '' }, ok: 'Rename' });
  if (!name) return;
  const fresh = locate(state.cols[cid], id); // look it up again: the collection may have been reloaded meanwhile
  if (!fresh) { toast('That item no longer exists.', 'err'); return; }
  fresh.item.name = name;
  await saveCol(cid);
  for (const t of state.tabs) if (t.cid === cid && t.itemId === id) t.ed.name = name;
  renderAll();
}

async function duplicateItem(cid, id) {
  const loc = locate(state.cols[cid], id);
  const copy = JSON.parse(JSON.stringify(loc.item));
  const reid = (it) => { it.id = uid(); if (Array.isArray(it.item)) it.item.forEach(reid); };
  reid(copy);
  copy.name = `${loc.item.name || 'Request'} copy`;
  loc.list.splice(loc.index + 1, 0, copy);
  await saveCol(cid);
  openItem(cid, copy.id, { pin: true });
}

/** Tabs of deleted items close; tabs with unsaved edits stay open as unsaved drafts instead. */
function keepDirtyAsDrafts(affected) {
  let kept = 0;
  state.tabs = state.tabs.filter((t) => {
    if (!affected(t)) return true;
    if (!t.dirty) return false;
    Object.assign(t, { cid: null, itemId: null });
    kept++;
    return true;
  });
  if (kept) toast(`${kept} tab${kept > 1 ? 's' : ''} with unsaved changes ${kept > 1 ? 'were' : 'was'} kept as unsaved draft${kept > 1 ? 's' : ''}.`, 'warn');
}

async function deleteItem(cid, id) {
  const loc = locate(state.cols[cid], id);
  const n = isFolder(loc.item) ? countRequests(loc.item.item) : 0;
  if (!(await ask({
    title: `Delete ${isFolder(loc.item) ? 'folder' : 'request'}?`,
    message: `"${loc.item.name}"${n ? ` and the ${n} request${n > 1 ? 's' : ''} in it` : ''} will be removed from the collection.`,
    ok: `Delete ${isFolder(loc.item) ? 'folder' : 'request'}`, danger: true,
  }))) return;
  const fresh = locate(state.cols[cid], id);
  if (!fresh) return;
  fresh.list.splice(fresh.index, 1);
  await saveCol(cid);
  const gone = new Set();
  const collect = (it) => { gone.add(it.id); if (Array.isArray(it.item)) it.item.forEach(collect); };
  collect(loc.item);
  keepDirtyAsDrafts((t) => t.cid === cid && gone.has(t.itemId));
  state.active = Math.min(state.active, state.tabs.length - 1);
  persistTabs();
  renderAll();
}

export async function newCollection(folder = '') {
  const name = await ask({ title: folder ? `New collection in ${folder}` : 'New collection', input: { label: 'Collection name', placeholder: 'e.g. Payments API' }, ok: 'Create collection' });
  if (!name) return;
  const doc = { info: { name, schema: SCHEMA_V21, _postman_id: uid() }, item: [] };
  const id = await backend.collections.create(doc, folder);
  state.open.add(id);
  openCategory(folder);
  await refreshCollections();
  state.view = 'collections';
  renderSidebar();
  toast(`Created ${name}`);
}

async function duplicateCollection(cid) {
  const col = JSON.parse(JSON.stringify(await withCol(cid)));
  col.info.name = `${col.info.name} copy`;
  col.info._postman_id = uid();
  const reid = (it) => { it.id = uid(); if (Array.isArray(it.item)) it.item.forEach(reid); };
  col.item.forEach(reid);
  await backend.collections.create(col, folderOf(state.colList, cid)); // the copy sits next to the original
  await refreshCollections();
  renderSidebar();
}

async function deleteCollection(cid, name) {
  if (!(await ask({ title: 'Delete collection?', message: `"${name}" and every request in it will be deleted${backend.mode === 'local' ? ` (the file ${cid} in your data folder)` : ''}.`, ok: 'Delete collection', danger: true }))) return;
  await backend.collections.remove(cid);
  delete state.cols[cid];
  keepDirtyAsDrafts((t) => t.cid === cid);
  state.active = Math.min(state.active, state.tabs.length - 1);
  persistTabs();
  await refreshCollections();
  renderAll();
}

async function exportCollection(cid) {
  const col = await withCol(cid);
  download(baseName(cid), JSON.stringify(col, null, 2));
}
