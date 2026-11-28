// The git layout (Postman v3 folders and *.environment.yaml files): the setting, converting a document either way,
// exporting as Postman v2.1, and importing a zipped v3 collection folder. Local mode only: these are server routes.
import { download } from './dom.js';
import { toast } from './ui.js';
import { API_TOKEN, api } from './storage.js';
import { GLOBALS_ID, backend, saveOpen, state } from './state.js';
import { refreshCollections, refreshEnvironments, setActiveEnv } from './data.js';
import { persistTabs } from './tabs.js';
import { ask } from './dialog.js';

export const gitLayoutAvailable = () => backend.mode === 'local';
/** A v3 collection's id ends in "/"; a YAML environment's in ".environment.yaml". */
export const isV3 = (kind, id) => (kind === 'collections' ? id.endsWith('/') : /\.environment\.ya?ml$/i.test(id));

export async function getGitLayout() { return (await api('GET', '/api/settings/git-layout')).enabled === true; }
export async function setGitLayout(enabled) { return (await api('PUT', '/api/settings/git-layout', { enabled })).enabled; }

/** Convert a collection or environment to the other layout. Open tabs, the open tree and the active environment
 *  follow the new id; the original goes to .apiman/backups. */
export async function convertDoc(kind, id, name) {
  const toV3 = !isV3(kind, id);
  const what = kind === 'collections' ? 'collection' : 'environment';
  const ok = await ask({
    title: toV3 ? `Convert to the git layout?` : 'Convert to a JSON file?',
    message: toV3
      ? `"${name}" becomes ${kind === 'collections' ? 'a folder with one YAML file per request' : 'a .environment.yaml file'} (Postman's v3 format), so a change shows as a small diff in git. Secret values stay on this computer, out of the files. The original file moves to .apiman/backups.`
      : `"${name}" becomes one Postman v2.1 JSON file. The ${what}'s current files move to .apiman/backups.`,
    ok: 'Convert',
  });
  if (!ok) return null;
  const dirty = state.tabs.some((t) => t.dirty && t.cid === id);
  if (dirty) { toast('Save or close the changed requests of this collection first.', 'warn'); return null; }
  let res;
  try {
    res = await api('POST', '/api/convert', { kind, id, to: toV3 ? 'v3' : 'json' });
  } catch (e) {
    if (!/^Converting would change/.test(e.message)) { toast(e.message, 'err'); return null; }
    if (!(await ask({ title: 'Convert anyway?', message: `${e.message}\n\nConverting anyway may drop what differs. The original is kept in .apiman/backups.`, ok: 'Convert anyway', danger: true, pre: true }))) return null;
    try { res = await api('POST', '/api/convert', { kind, id, to: toV3 ? 'v3' : 'json', force: true }); } catch (e2) { toast(e2.message, 'err'); return null; }
  }
  if (kind === 'collections') {
    if (state.cols[id]) { state.cols[res.id] = state.cols[id]; delete state.cols[id]; }
    if (state.open.has(id)) { state.open.delete(id); state.open.add(res.id); saveOpen(); }
    for (const t of state.tabs) if (t.cid === id) { t.cid = res.id; if (res.items && res.items[t.itemId]) t.itemId = res.items[t.itemId]; }
    persistTabs();
    await refreshCollections();
    delete state.cols[res.id]; // reload from the server on next use: the new layout's ids are authoritative
  } else {
    const wasActive = state.activeEnv === id;
    await refreshEnvironments();
    if (wasActive) setActiveEnv(res.id);
  }
  toast(toV3 ? `Converted to the git layout: ${res.id}` : `Converted to ${res.id}`, 'ok');
  return res;
}

/** Download a document as Postman v2.1 JSON, from the server: no private data, secret values left empty. */
export async function exportDoc(kind, id, fallbackName) {
  const r = await fetch(`/api/export/${kind}/${encodeURIComponent(id)}`, { headers: API_TOKEN ? { 'X-ApiMan-Token': API_TOKEN } : {} });
  if (!r.ok) { const d = await r.json().catch(() => ({})); toast(d.error || r.statusText, 'err'); return; }
  const cd = r.headers.get('Content-Disposition') || '';
  const m = /filename\*=UTF-8''([^;]+)/.exec(cd);
  download(m ? decodeURIComponent(m[1]) : `${fallbackName || 'export'}.json`, await r.blob());
}

/** A zipped v3 collection folder, unpacked into postman/collections/<Name>/. */
export async function importV3Zip(file) {
  const buf = new Uint8Array(await file.arrayBuffer());
  let bin = '';
  for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode(...buf.subarray(i, i + 0x8000));
  const res = await api('POST', '/api/import/v3-zip', { name: file.name, data: btoa(bin) });
  state.open.add(res.id);
  saveOpen();
  await refreshCollections();
  return res;
}

export const canConvertEnv = (id) => id !== GLOBALS_ID;
