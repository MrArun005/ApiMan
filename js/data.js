// Loading and saving collections and environments through the backend.
import { GLOBALS_ID, backend, ls, state } from './state.js';
import { KINDS } from './storage.js';
import { ensureIds } from './model.js';
import { renderSidebar } from './sidebar.js';
import { renderAuth, renderResolved } from './editor.js';
import { renderDiff } from './diff-view.js';
import { renderEnvPicker } from './doc-dialogs.js';

// =====================================================================================================
// Data loading
// =====================================================================================================
export async function loadCol(id) {
  const doc = await backend.collections.get(id);
  KINDS.collections.validate(doc);
  if (ensureIds(doc.item)) await backend.collections.put(id, doc).catch(() => {}); // stable ids keep tabs attached
  state.cols[id] = doc;
  return doc;
}
export async function saveCol(id) {
  try {
    await backend.collections.put(id, state.cols[id]);
  } catch (e) {
    if (!e.conflict) throw e;
    await loadCol(id); // show the other window's version; the user's edit stays in its (still unsaved) tab
    renderSidebar();
    throw new Error('This collection was changed in another window, so ApiMan reloaded it. Save again to apply your change on top.');
  }
}
/** Change a stored environment/collection and save it; if another window saved first, reload and re-apply once. */
export async function mutateDoc(kind, id, mutate) {
  for (let attempt = 0; attempt < 2; attempt++) {
    const doc = kind === 'environments' ? state.envs[id] : state.cols[id];
    if (!doc || !mutate(doc)) return;
    try { await backend[kind].put(id, doc); return; } catch (e) {
      if (!e.conflict || attempt) throw e;
      const fresh = await backend[kind].get(id);
      if (kind === 'environments') state.envs[id] = fresh; else { ensureIds(fresh.item); state.cols[id] = fresh; }
    }
  }
}

export async function refreshCollections() {
  state.colList = await backend.collections.list();
  const ids = new Set(state.colList.map((c) => c.id));
  for (const id of Object.keys(state.cols)) if (!ids.has(id)) delete state.cols[id];
  const want = state.colList.filter((c) => (state.open.has(c.id) || state.filter || state.tabs.some((t) => t.cid === c.id)) && !state.cols[c.id]);
  await Promise.all(want.map((c) => loadCol(c.id).catch(() => {})));
}

export async function refreshEnvironments() {
  const all = await backend.environments.list();
  state.envList = all.filter((e) => e.id !== GLOBALS_ID);
  await Promise.all(all.map(async (e) => { try { state.envs[e.id] = await backend.environments.get(e.id); } catch { /* unreadable */ } }));
  if (state.activeEnv && !state.envs[state.activeEnv]) setActiveEnv('');
  let chosenBefore = true;
  try { chosenBefore = localStorage.getItem('apiman:activeEnv') !== null; } catch { /* storage blocked */ }
  if (!chosenBefore && state.envList.length === 1) setActiveEnv(state.envList[0].id);
}

export async function ensureGlobals() {
  if (!state.envs[GLOBALS_ID]) {
    if ((await backend.environments.list()).some((e) => e.id === GLOBALS_ID)) {
      throw new Error('globals.json exists but could not be read (is it valid JSON?). Fix or remove it; ApiMan will not overwrite it.');
    }
    const doc = { name: 'Globals', values: [], _postman_variable_scope: 'globals' };
    await backend.environments.put(GLOBALS_ID, doc);
    state.envs[GLOBALS_ID] = doc;
  }
  return state.envs[GLOBALS_ID];
}

export function setActiveEnv(id) {
  state.activeEnv = id;
  ls.set('apiman:activeEnv', id);
  renderEnvPicker();
  renderResolved();
  renderAuth();
  renderDiff();
}
