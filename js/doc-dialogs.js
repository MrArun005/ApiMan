// Dialogs that edit collections, folders and environments, the environment picker, variable peek.
import { $, h, icon } from './dom.js';
import { toast, ui } from './ui.js';
import { GLOBALS_ID, backend, scopesFor, state } from './state.js';
import { authIn, authOut, docIn, locate, scriptIn, scriptsOut } from './model.js';
import { merged } from './vars.js';
import { ensureGlobals, mutateDoc, refreshCollections, refreshEnvironments, saveCol, setActiveEnv } from './data.js';
import { cur } from './tabs.js';
import { folderOf, labelWithFolder, openCategory, renderSidebar, withCol } from './sidebar.js';
import { hideMenu, placePopover, showMenu } from './menus.js';
import { authForm, codeEditor, kvTable, renderAll, renderResolved } from './editor.js';
import { ask, closeDialog, dlgTabs, openDialog } from './dialog.js';
import { SECRET_HEADER } from './codegen.js';

function scriptsPair(model) {
  const mk = (key, label, ph) => ui.field(label, codeEditor({ value: model[key], mode: 'javascript', label, placeholder: ph.split('\n')[0], cls: 'short', onChange: (v) => { model[key] = v; } }));
  return [
    mk('pre', 'Pre-request: runs before every request inside', '// e.g. refresh a timestamp\npm.collectionVariables.set("now", Date.now());'),
    mk('test', 'Tests: run after every request inside', 'pm.test("No server errors", () => pm.expect(pm.response.code).to.be.below(500));'),
    ui.hint('Scripts run sandboxed: they can\'t make network calls of their own or read your stored data, and ApiMan asks before a script changes which server a request goes to.'),
  ];
}

/** Collection (folderId = null) or folder settings: name, auth, variables, scripts, docs. */
export async function editContainer(cid, folderId) {
  const col = await withCol(cid);
  const target = folderId ? locate(col, folderId).item : col;
  const isCol = !folderId;
  const model = {
    name: isCol ? col.info.name : target.name,
    auth: (() => { const a = authIn(target.auth); return a.type === 'inherit' ? { type: isCol ? 'noauth' : 'inherit' } : a; })(),
    vars: isCol ? (col.variable || []).map((v) => ({ key: v.key || '', value: String(v.value ?? ''), disabled: !!v.disabled, type: v.type === 'secret' ? 'secret' : 'default' })) : [],
    pre: scriptIn(target.event, 'prerequest'),
    test: scriptIn(target.event, 'test'),
    docs: docIn(isCol ? col.info.description : target.description),
  };
  const nameIn = ui.input({ value: model.name, spellcheck: 'false', onInput: (e) => { model.name = e.target.value; } });
  const varsBox = h('div');
  if (isCol) kvTable(varsBox, model.vars, { secret: true, placeholders: ['Variable', 'Value'] });
  const defs = [
    { key: 'auth', label: 'Auth', content: authForm(model.auth, { allowInherit: !isCol, inheritText: () => 'Uses the auth of the parent folder or collection.', onChange: () => {}, vars: () => merged(scopesFor(cid)), owner: () => cid || '' }) },
    ...(isCol ? [{ key: 'vars', label: 'Variables', content: [varsBox, ui.hint('Use as {{name}} anywhere in this collection. Environment values win over these when both exist.')] }] : []),
    { key: 'scripts', label: 'Scripts', content: scriptsPair(model) },
    { key: 'docs', label: 'Docs', content: ui.textarea({ prose: true, rows: 8, value: model.docs, onInput: (e) => { model.docs = e.target.value; } }) },
  ];
  openDialog({
    title: isCol ? 'Collection settings' : 'Folder settings',
    wide: true,
    tall: true,
    body: [ui.field('Name', nameIn), ...dlgTabs(defs)],
    buttons: [{ label: 'Save', primary: true, onClick: async () => {
      // apply to the CURRENT document (a conflict may have reloaded it since this dialog opened)
      const col = state.cols[cid] || await withCol(cid);
      const target = folderId ? (locate(col, folderId) || {}).item : col;
      if (!target) throw new Error('That folder no longer exists.');
      const auth = authOut(model.auth);
      if (auth && !(isCol && auth.type === 'noauth')) target.auth = auth; else delete target.auth;
      const ev = scriptsOut(target.event, model.pre, model.test);
      if (ev) target.event = ev; else delete target.event;
      if (isCol) {
        col.info.name = model.name.trim() || col.info.name;
        col.variable = model.vars.filter((v) => v.key).map((v) => ({ key: v.key, value: v.value, ...(v.disabled ? { disabled: true } : {}), ...(v.type === 'secret' ? { type: 'secret' } : {}) }));
        if (model.docs) col.info.description = model.docs; else delete col.info.description;
      } else {
        target.name = model.name.trim() || target.name;
        if (model.docs) target.description = model.docs; else delete target.description;
      }
      await saveCol(cid);
      await refreshCollections();
      renderAll();
      toast('Settings saved');
      return true;
    } }],
  });
}

export async function editEnvironment(id, folder = '') {
  const isGlobals = id === GLOBALS_ID;
  const doc = id ? (isGlobals ? await ensureGlobals() : state.envs[id]) : { name: '', values: [], _postman_variable_scope: 'environment' };
  if (!doc) return;
  const rows = doc.values.map((v) => ({ key: v.key || '', value: String(v.value ?? ''), disabled: v.enabled === false, type: v.type === 'secret' ? 'secret' : 'default' }));
  const openedKeys = new Set(rows.map((r) => r.key)); // to tell variables added elsewhere from ones deleted here
  const nameIn = ui.input({ value: isGlobals ? 'Globals' : doc.name, placeholder: 'e.g. Local, Staging, Production', disabled: isGlobals, spellcheck: 'false' });
  const box = h('div');
  const dupNote = h('div');
  const checkDups = () => { // the last one wins (like Postman): say so, rather than quietly sending somewhere else
    const seen = new Map();
    for (const r of rows) if (r.key && !r.disabled) seen.set(r.key, (seen.get(r.key) || 0) + 1);
    const dups = [...seen].filter(([, n]) => n > 1).map(([k]) => k);
    dupNote.replaceChildren(dups.length ? ui.note(`${dups.map((k) => `"${k}"`).join(', ')} ${dups.length > 1 ? 'are' : 'is'} defined more than once: only the last one is used. Delete or rename the others.`, 'warn') : '');
  };
  kvTable(box, rows, { secret: true, placeholders: ['Variable', 'Value'], onChange: checkDups });
  checkDups();
  const activateCheck = ui.check({ label: 'Use this environment', checked: !id || id === state.activeEnv });
  const activate = activateCheck.input;
  openDialog({
    title: isGlobals ? 'Globals' : id ? 'Edit environment' : folder ? `New environment in ${folder}` : 'New environment',
    wide: true,
    body: [
      isGlobals ? ui.hint('Globals apply everywhere, with the lowest priority: environment and collection values win.') : ui.field('Name', nameIn),
      box,
      dupNote,
      ui.hint('Secret values are hidden on screen. Like everything in ApiMan they are stored only on this computer.'),
      isGlobals ? null : activateCheck,
    ],
    buttons: [
      ...(id && !isGlobals ? [{ label: 'Delete', danger: true, onClick: async () => { closeDialog(); await deleteEnvironment(id); return false; } }] : []),
      { label: 'Save', primary: true, onClick: async () => {
        const name = isGlobals ? 'Globals' : nameIn.value.trim();
        if (!name) { toast('Give the environment a name.', 'warn'); return false; }
        const values = rows.filter((r) => r.key).map((r) => ({ key: r.key, value: r.value, type: r.type === 'secret' ? 'secret' : 'default', enabled: !r.disabled }));
        let envId = id;
        if (id) {
          if (!state.envs[id]) throw new Error('This environment no longer exists (deleted in another window?).');
          // On a conflict mutateDoc reloads and re-applies: rows edited here win, rows another window added are kept.
          await mutateDoc('environments', id, (d) => {
            const mine = new Set(values.map((v) => v.key));
            d.name = name;
            d.values = [...values, ...(d.values || []).filter((v) => !openedKeys.has(v.key) && !mine.has(v.key))];
            return true;
          });
        }
        else { doc.name = name; doc.values = values; envId = await backend.environments.create(doc, folder); openCategory(folder); }
        await refreshEnvironments();
        if (!isGlobals) setActiveEnv(activate.checked ? envId : (state.activeEnv === envId ? '' : state.activeEnv));
        renderSidebar();
        renderResolved();
        toast('Environment saved');
        return true;
      } },
    ],
  });
}

export async function duplicateEnvironment(id) {
  const copy = JSON.parse(JSON.stringify(state.envs[id]));
  copy.name = `${copy.name} copy`;
  await backend.environments.create(copy, folderOf(state.envList, id));
  await refreshEnvironments();
  renderSidebar();
  renderEnvPicker();
}

export async function deleteEnvironment(id) {
  if (!(await ask({ title: 'Delete environment?', message: `"${state.envs[id].name}" and its variables will be deleted.`, ok: 'Delete environment', danger: true }))) return;
  await backend.environments.remove(id);
  delete state.envs[id];
  if (state.activeEnv === id) setActiveEnv('');
  await refreshEnvironments();
  renderSidebar();
  renderEnvPicker();
}

export function renderEnvPicker() {
  const sel = $('#envSelect');
  sel.replaceChildren(h('option', { value: '' }, 'No environment'),
    ...state.envList.map((e) => h('option', { value: e.id, ...(e.id === state.activeEnv ? { selected: true } : {}) }, labelWithFolder(e))),
    h('option', { value: '__new' }, '+ New environment…'));
  sel.value = state.activeEnv || '';
  $('#envDot').classList.toggle('ok', !!state.activeEnv); // Dot: live when an environment is active
  const env = state.envList.find((e) => e.id === state.activeEnv);
  const base = env && state.envs[env.id] && (state.envs[env.id].values || []).find((v) => v.enabled !== false && /^base_?url$/i.test(v.key || ''));
  let host = '';
  try { host = base && base.value ? new URL(base.value).host : ''; } catch { /* not a URL yet */ }
  $('#envName').textContent = env ? labelWithFolder(env) : 'No environment';
  $('#envHost').textContent = host;
  $('#envBtn').setAttribute('aria-label', `Environment: ${env ? labelWithFolder(env) : 'none'}`);
}

export function peekVariables(anchor) {
  const t = cur();
  const sections = [
    ['Environment', state.activeEnv && state.envs[state.activeEnv] ? state.envs[state.activeEnv].values : null, state.activeEnv && state.envs[state.activeEnv] && state.envs[state.activeEnv].name],
    ['Collection', t && t.cid && state.cols[t.cid] ? state.cols[t.cid].variable || [] : null, t && t.cid && state.cols[t.cid] && state.cols[t.cid].info.name],
    ['Globals', state.envs[GLOBALS_ID] ? state.envs[GLOBALS_ID].values : [], ''],
  ];
  const pop = $('#popover');
  const peek = h('div', { class: 'peek' });
  for (const [label, values, name] of sections) {
    peek.append(ui.sectionHead(name ? `${label}: ${name}` : label));
    if (!values) { peek.append(ui.hint(label === 'Environment' ? 'No environment selected.' : 'Open a saved request to see its collection variables.')); continue; }
    const on = values.filter((v) => v.key && v.enabled !== false && !v.disabled);
    if (!on.length) { peek.append(ui.hint('No variables.')); continue; }
    peek.append(h('table', { class: 'grid' }, h('tbody', null, on.map((v) => {
      const secret = v.type === 'secret' || SECRET_HEADER.test(v.key) || /key$/i.test(v.key);
      const value = String(v.value ?? '');
      const cell = h('td', { class: 'v', title: secret ? '' : value }, secret ? '••••••••' : value);
      let shown = false;
      return h('tr', null, h('td', { title: v.key }, v.key), cell,
        h('td', { class: 'r' }, secret ? ui.iconButton('eye', `Show ${v.key}`, (e) => { shown = !shown; cell.textContent = shown ? value : '••••••••'; cell.title = shown ? value : ''; e.currentTarget.replaceChildren(icon(shown ? 'eyeOff' : 'eye')); }, { size: 'small' }) : null));
    }))));
  }
  peek.append(ui.actions(
    ui.button({ label: state.activeEnv ? 'Edit environment' : 'New environment', size: 'small', onClick: () => { hideMenu(); if (state.activeEnv) editEnvironment(state.activeEnv); else editEnvironment(null); } }),
    ui.button({ label: 'Edit globals', size: 'small', onClick: () => { hideMenu(); editEnvironment(GLOBALS_ID); } })));
  pop.replaceChildren(peek);
  pop.setAttribute('role', 'dialog'); // a table and buttons, not a menu
  pop.setAttribute('aria-label', 'Variables in use');
  placePopover(pop, anchor);
  showMenu.anchor = anchor;
  (peek.querySelector('button') || pop).focus();
}
