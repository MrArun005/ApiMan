// The data folder: live reloads when files change, switching folders, browser-mode folder access.
import { $ } from './dom.js';
import { toast, ui } from './ui.js';
import { GLOBALS_ID, backend, ls, saveOpen, setBackend, state, workspace } from './state.js';
import { api, browserStore, idbHandle, lastWriteAt, makeBackend } from './storage.js';
import { fromItem, locate } from './model.js';
import { refreshCollections, refreshEnvironments } from './data.js';
import { restoreTabs, writeTabs } from './tabs.js';
import { renderAll } from './editor.js';
import { ask, openDialog } from './dialog.js';
import { renderEnvPicker } from './doc-dialogs.js';

/** Local mode: every few seconds, has anything in the data folder changed (another app, git pull, an editor, a
 *  teammate's sync)? Then collections, environments and Robot projects reload; tabs you're editing are kept. */
export function watchDataFolder() {
  let sig = null, busy = false;
  const tick = async () => {
    if (busy || document.visibilityState !== 'visible') return;
    busy = true;
    try {
      const r = await api('GET', '/api/changes');
      if (sig && r.sig !== sig) {
        // right after our own write the change may be ours, or a file someone dropped in at the same moment: never
        // swallow it, look again once the write has settled (a reload after our own save costs nothing)
        if (Date.now() - lastWriteAt < 2000) return;
        await reloadFromDisk();
      }
      sig = r.sig;
    } catch { /* the server restarting: try again next time */ } finally { busy = false; }
  };
  setInterval(tick, 3000);
  document.addEventListener('visibilitychange', tick);
  tick();
}
async function reloadFromDisk() {
  const editing = new Set(state.tabs.filter((t) => t.dirty && t.cid).map((t) => t.cid));
  for (const cid of Object.keys(state.cols)) if (!editing.has(cid)) delete state.cols[cid];
  await Promise.all([refreshCollections(), refreshEnvironments()]);
  for (const t of state.tabs) { // a request you haven't edited shows its new version
    if (!t.cid || t.dirty || !state.cols[t.cid]) continue;
    const loc = locate(state.cols[t.cid], t.itemId);
    if (loc) t.ed = fromItem(loc.item);
  }
  renderEnvPicker();
  renderAll();
  document.dispatchEvent(new Event('apiman:datachanged'));
}
/** Settings → Data folder → Change: any folder; ApiMan reads its collections, environments and Robot projects. */
export async function changeDataFolder() {
  const shell = window.pywebview && window.pywebview.api;
  const path = shell && shell.choose_folder ? await shell.choose_folder()
    : await ask({ title: 'Data folder', message: 'The folder with your collections, environments and Robot projects (subfolders are found too):', input: state.dataDir || '', ok: 'Use this folder' });
  if (!path) return;
  if (state.tabs.some((t) => t.dirty) && !(await ask({ title: 'Switch folder?', message: 'Tabs with unsaved changes will close, and the changes will be lost.', ok: 'Switch folder', danger: true }))) return;
  writeTabs();
  await workspace.flush();
  const r = await api('POST', '/api/data-folder', { path });
  toast(`Using ${r.dataDir}`, 'ok');
  setTimeout(() => location.reload(), 400);
}

// ---------- browser-mode folder ----------
export const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
/** The side-foot line and button once a folder holds the data. */
function showFolder(dir) {
  $('#dataDir').textContent = `Folder "${dir.name}" on this computer`;
  $('#workspaceName').textContent = dir.name;
  $('#dataDir').title = 'Collections, environments, open tabs and settings are saved in this folder.';
  const btn = $('#btnFolder');
  btn.hidden = false;
  btn.textContent = 'Change folder';
  btn.onclick = () => pickFolder().catch((e) => e.name !== 'AbortError' && toast(e.message, 'err'));
}
/** Switches the data to this folder: its workspace state wins; a folder used for the first time is offered this browser's data. */
export async function useFolder(dir, { starting = false } = {}) {
  if (!starting) { writeTabs(); await workspace.flush(); } // the old place keeps your latest tabs
  setBackend(makeBackend('browser', dir));
  showFolder(dir);
  const fresh = await workspace.load();
  if (fresh) await offerCopyIn(dir);
  if (starting) return;
  if (!fresh) { try { sessionStorage.removeItem('apiman:outs'); } catch { /* none */ } } // kept responses belonged to the old tabs
  state.cols = {};
  state.envs = {};
  state.tabs = [];
  state.active = -1;
  await Promise.all([refreshCollections(), refreshEnvironments()]);
  await restoreTabs();
  renderEnvPicker();
  renderAll();
}
export async function pickFolder() {
  if (state.tabs.some((t) => t.dirty && t.cid) && !(await ask({ title: 'Switch folder?', message: 'Tabs from the current collections will close, and their unsaved changes will be lost.', ok: 'Switch folder', danger: true }))) return;
  const dir = await window.showDirectoryPicker({ id: 'apiman', mode: 'readwrite' });
  await idbHandle('set', dir);
  await useFolder(dir);
  toast(`Saving to the "${dir.name}" folder`, 'ok');
}
/** Start-up question in website mode: where your data lives. Resolves to a usable folder handle, or null to keep
 *  it in this browser for now (remembered until this browser session ends, so the next visit asks again). */
export function askDataFolder(remembered) {
  return new Promise((resolve) => {
    let done = false;
    const settle = (v) => { if (!done) { done = true; resolve(v); } };
    const keepHere = () => { try { sessionStorage.setItem('apiman:browserOnly', '1'); } catch { /* asks again */ } settle(null); return true; };
    const choose = () => {
      // Called straight from the click, so the browser lets the folder picker / permission prompt open.
      const p = remembered
        ? remembered.requestPermission({ mode: 'readwrite' }).then((r) => (r === 'granted' ? remembered : null))
        : window.showDirectoryPicker({ id: 'apiman', mode: 'readwrite' });
      return p.then(async (dir) => {
        if (!dir) { toast('ApiMan needs permission to use the folder. Choose Reconnect and allow it.', 'warn'); return false; }
        if (!remembered) await idbHandle('set', dir).catch(() => {});
        settle(dir);
        return true;
      }, (e) => { if (e.name !== 'AbortError') toast(e.message, 'err'); return false; });
    };
    openDialog({
      background: true,
      title: remembered ? `Reconnect the “${remembered.name}” folder?` : 'Where should ApiMan keep your data?',
      body: ui.hint(remembered
        ? 'Your collections, environments, open tabs and settings are saved in this folder. The browser asks for permission again after it restarts.'
        : 'Choose a folder on this computer for your collections, environments, open tabs and settings. They are saved there as plain files you can back up. If you keep them in this browser instead, ApiMan asks again on your next visit.'),
      confirm: true,
      cancel: false,
      buttons: [
        { label: 'Keep in this browser for now', onClick: keepHere },
        { label: remembered ? 'Reconnect' : 'Choose folder…', primary: true, onClick: choose },
      ],
      onClose: () => settle(null), // closed with Esc or the close button: this browser, and ask again next time
    });
  });
}
/** A folder used for the first time: copy this browser's collections and environments in (never deletes, never
 *  overwrites: a clashing name gets a new file name). The workspace state was already written by workspace.load(). */
async function offerCopyIn(dir) {
  const src = { collections: browserStore('collections'), environments: browserStore('environments') };
  const lists = { collections: await src.collections.list(), environments: await src.environments.list() };
  const what = [lists.collections.length && plural(lists.collections.length, 'collection'), lists.environments.length && plural(lists.environments.length, 'environment')].filter(Boolean).join(' and ');
  if (!what) return;
  if (!(await ask({
    title: `Copy your browser data into “${dir.name}”?`,
    message: `This browser holds ${what}. Copy them into the folder? Nothing is deleted from this browser, and files already in the folder are kept.`,
    ok: 'Copy into folder', cancel: 'Not now',
  }))) return;
  try {
    const moved = { collections: new Map(), environments: new Map() };
    for (const kind of ['collections', 'environments']) {
      const dest = backend[kind];
      const have = new Set((await dest.list()).map((d) => d.id.toLowerCase()));
      for (const { id } of lists[kind]) {
        const doc = await src[kind].get(id);
        if (kind === 'environments' && id === GLOBALS_ID && have.has(GLOBALS_ID)) { // one Globals: add the variables it lacks
          const g = await dest.get(GLOBALS_ID);
          const keys = new Set((g.values || []).map((v) => v.key));
          g.values = [...(g.values || []), ...(doc.values || []).filter((v) => !keys.has(v.key))];
          await dest.put(GLOBALS_ID, g);
          continue;
        }
        let nid = id;
        if (have.has(id.toLowerCase())) nid = await dest.create(doc); else await dest.put(id, doc);
        have.add(nid.toLowerCase());
        if (nid !== id) moved[kind].set(id, nid);
      }
    }
    // Tabs, open folders and the chosen environment follow a copy that got a new file name.
    const col = (id) => moved.collections.get(id) || id;
    const tabs = ls.get('apiman:tabs', null);
    if (tabs && Array.isArray(tabs.tabs) && moved.collections.size) ls.set('apiman:tabs', { ...tabs, tabs: tabs.tabs.map((t) => (t && t.cid ? { ...t, cid: col(t.cid) } : t)) });
    if (moved.collections.size) {
      state.open = new Set([...state.open].map((k) => { const i = String(k).indexOf(':'); return i === -1 ? col(k) : col(k.slice(0, i)) + k.slice(i); }));
      saveOpen();
    }
    if (moved.environments.has(state.activeEnv)) { state.activeEnv = moved.environments.get(state.activeEnv); ls.set('apiman:activeEnv', state.activeEnv); }
    toast(`Copied ${what} into "${dir.name}"`, 'ok');
  } catch (e) {
    toast(`Couldn't copy everything into the folder: ${e.message}`, 'err');
  }
}
