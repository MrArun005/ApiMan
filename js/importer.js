// Importing files: Postman collections and environments, OpenAPI, cURL.
import { $, $$, h } from './dom.js';
import { SCHEMA_V21 } from './util.js';
import { toast, ui } from './ui.js';
import { GLOBALS_ID, backend, state } from './state.js';
import { countRequests, ensureIds } from './model.js';
import { ensureGlobals, refreshCollections, refreshEnvironments, setActiveEnv } from './data.js';
import { newTab, openTab } from './tabs.js';
import { openCategory, renderSidebar } from './sidebar.js';
import { closeDialog, dlgPrimary, dlgTabs, dlgTabsOf, openDialog } from './dialog.js';
import { renderEnvPicker } from './doc-dialogs.js';
import { parseSpecText } from './yaml.js';
import { isOpenApi, openApiToCollection } from './openapi.js';
import { parseCurl } from './curl.js';
import { gitLayoutAvailable, importV3Zip } from './git-layout.js';

// ---------- import ----------
/** folder: import into that folder of the data folder ("Import here" on a category row). */
export function openImport(start = 'file', folder = '') {
  const fileIn = ui.input({ type: 'file', 'aria-label': 'Files to import', accept: `.json,.yaml,.yml,application/json,application/yaml${gitLayoutAvailable() ? ',.zip,application/zip' : ''}`, multiple: true, hidden: true, onchange: (e) => importFiles([...e.target.files], folder) });
  const drop = h('div', {
    class: 'empty-state drop',
    ondragover: (e) => { e.preventDefault(); },
    ondrop: (e) => { e.preventDefault(); importFiles([...e.dataTransfer.files], folder); },
  }, h('p', null, `Drop Postman collections or environments (v2.1 JSON), OpenAPI / Swagger specs (JSON or YAML)${gitLayoutAvailable() ? ', or a zipped Postman v3 collection folder' : ''} here.`),
    ui.button({ label: 'Choose files', size: 'small', onClick: () => fileIn.click() }), fileIn);
  const curlIn = ui.textarea({ code: true, 'aria-label': 'cURL command', rows: 10, placeholder: "curl -X POST 'https://api.example.com/items' \\\n  -H 'Authorization: Bearer …' \\\n  -H 'Content-Type: application/json' \\\n  --data-raw '{\"name\":\"x\"}'" });
  const pasteIn = ui.textarea({ code: true, 'aria-label': 'Postman collection, environment, or OpenAPI spec', rows: 10, placeholder: 'Paste a Postman collection or environment (JSON),\nor an OpenAPI / Swagger spec (JSON or YAML)' });
  const defs = [
    { key: 'file', label: 'File', content: [drop, ui.hint('In Postman: ⋯ on a collection → Export → Collection v2.1. An OpenAPI spec becomes a collection with example bodies, auth and tests that check each response against the spec.')] },
    { key: 'curl', label: 'cURL', content: [curlIn] },
    { key: 'paste', label: 'Paste', content: [pasteIn] },
  ];
  const run = {
    file: () => fileIn.click(),
    curl: () => { try { const ed = parseCurl(curlIn.value); closeDialog(); openTab(newTab({ ed, dirty: true })); toast('Imported from cURL'); } catch (e) { toast(e.message, 'err'); } },
    paste: async () => { try { await importJson(parseSpecText(pasteIn.value), 'The pasted text', folder); closeDialog(); } catch (e) { toast(e.message, 'err'); } },
  };
  let activeKey = 'file';
  const updateImport = () => {
    const btn = dlgPrimary(curlIn);
    if (!btn) return;
    const ready = activeKey === 'curl' ? curlIn.value.trim() : activeKey === 'paste' ? pasteIn.value.trim() : '';
    btn.disabled = !ready;
    btn.title = activeKey === 'file' ? 'Choose or drop files above; they import right away.' : '';
  };
  curlIn.addEventListener('input', updateImport);
  pasteIn.addEventListener('input', updateImport);
  const tabsAndPanes = dlgTabs(defs, (k) => { activeKey = k; updateImport(); });
  openDialog({
    title: folder ? `Import into ${folder}` : 'Import', body: tabsAndPanes, onOpen: updateImport, focus: '#dlgBody .dlg-tabs .on',
    buttons: [{ label: 'Import', primary: true, onClick: () => { run[activeKey](); return false; } }],
  });
  if (start !== 'file') { const tab = dlgTabsOf(curlIn)[start === 'curl' ? 1 : 2]; if (tab) tab.click(); }
  setTimeout(() => { if (start === 'curl') curlIn.focus(); }, 50);
}

export async function importFiles(files, folder = '') {
  let ok = 0;
  for (const f of files) {
    try {
      if (/\.zip$/i.test(f.name)) {
        if (!gitLayoutAvailable()) throw new Error('Zipped collections import in the desktop app or with python3 server.py.');
        const res = await importV3Zip(f);
        state.view = 'collections';
        renderSidebar();
        toast(`Imported "${res.name}" (git layout): ${res.id}`, 'ok');
      } else await importJson(parseSpecText(await f.text()), f.name, folder);
      ok++;
    } catch (e) { toast(`${f.name}: ${e.message}`, 'err'); }
  }
  if (ok) closeDialog();
}

async function importJson(data, label, folder = '') {
  if (isOpenApi(data)) {
    const col = openApiToCollection(data);
    await importJson(col, label, folder);
    const creds = col.variable.filter((v) => v.key !== 'baseUrl').map((v) => v.key);
    toast(`Imported ${countRequests(col.item)} requests from "${col.info.name}".${creds.length ? ` Set ${creds.join(', ')} in its variables.` : ''}`);
    return;
  }
  if (data && data.info && Array.isArray(data.item)) {
    ensureIds(data.item);
    data.info.schema = data.info.schema || SCHEMA_V21;
    const id = await backend.collections.create(data, folder);
    state.open.add(id);
    openCategory(folder);
    await refreshCollections();
    state.view = 'collections';
    renderSidebar();
    let scripts = 0;
    const count = (ev) => { if (Array.isArray(ev) && ev.some((e) => e && e.script)) scripts++; };
    count(data.event);
    const walk = (items) => items.forEach((it) => { count(it.event); if (Array.isArray(it.item)) walk(it.item); });
    walk(data.item);
    toast(`Imported "${data.info.name}"${scripts ? `. Its ${scripts} script${scripts > 1 ? 's' : ''} will run sandboxed, with no network access.` : ''}`);
    return;
  }
  if (data && typeof data.name === 'string' && Array.isArray(data.values)) {
    if (data._postman_variable_scope === 'globals') {
      const g = await ensureGlobals();
      for (const v of data.values) { const e = g.values.find((x) => x.key === v.key); if (e) Object.assign(e, v); else g.values.push(v); }
      await backend.environments.put(GLOBALS_ID, g);
      await refreshEnvironments();
      toast('Imported globals');
    } else {
      const id = await backend.environments.create(data, folder);
      openCategory(folder);
      await refreshEnvironments();
      if (!state.activeEnv) setActiveEnv(id);
      renderEnvPicker();
      toast(`Imported environment "${data.name}"`);
    }
    state.view = 'environments';
    renderSidebar();
    return;
  }
  if (data && Array.isArray(data.requests)) throw new Error('This is an old Postman v1 collection. In Postman, export it again as Collection v2.1.');
  if (data && typeof data === 'object' && (data.openapi || data.swagger)) throw new Error(`${label} looks like OpenAPI, but it has no "paths" (or it's Swagger 1.x, which isn't supported).`);
  throw new Error(`${label} isn't a Postman collection, environment, or OpenAPI spec.`);
}
