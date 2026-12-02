// The command palette (Ctrl/Cmd+K): saved requests, environments and actions, found from one box.

import { $, $$, h, icon, MOD } from './dom.js';
import { hideMenu } from './menus.js';
import { backend, state } from './state.js';
import { labelWithFolder, newCollection, withCol } from './sidebar.js';
import { eachRequest, itemMethod } from './model.js';
import { cur, newTab, openItem, openTab, toggleSidebar } from './tabs.js';
import { send } from './actions.js';
import { setActiveEnv } from './data.js';
import { toast, ui } from './ui.js';
import { editEnvironment } from './doc-dialogs.js';
import { openImport } from './importer.js';
import { openRunner } from './runner.js';
import { showAutomation } from './automation.js';
import { anyDialogOpen, closeOnClickAway } from './dialog.js';
import { effectiveTheme } from './appearance.js';
import { openSettings } from './settings.js';
import { openAccounts, openRepo, syncNow } from './hosting-ui.js';
import { checkForUpdates } from './update-ui.js';
import { openAi } from './ai-ui.js';
/** Command palette (Ctrl/Cmd+K): every saved request, environment and action, found from one box. Enter opens or runs the
 *  highlighted entry; Ctrl/Cmd+Enter on a request opens it and sends it. */
export async function openPalette() {
  const dlg = $('#palette');
  if (dlg.open) { $('#palInput').focus(); return; }
  if (anyDialogOpen()) return; // one modal at a time
  hideMenu();
  await Promise.all(state.colList.map((c) => withCol(c.id).catch(() => {})));
  const entries = [];
  for (const c of state.colList) {
    const col = state.cols[c.id];
    if (!col) continue;
    eachRequest(col.item || [], (it, parents) => entries.push({
      kind: 'request', label: it.name || 'Untitled', method: itemMethod(it), sub: [c.name, ...parents.map((f) => f.name)].join(' / '),
      run: (andSend) => { openItem(c.id, it.id); if (andSend) setTimeout(() => { if (cur()) send(); }, 0); },
    }));
  }
  for (const e of state.envList) {
    entries.push({ kind: 'environment', label: labelWithFolder(e), sub: e.id === state.activeEnv ? 'active now' : 'switch to it', run: () => setActiveEnv(e.id) });
  }
  const act = (label, sub, ic, run) => entries.push({ kind: 'action', label, sub, icon: ic, run });
  act('New request', 'opens a tab', 'plus', () => { openTab(newTab()); $('#url').focus(); });
  act('New collection', 'in the data folder', 'folder', () => newCollection().catch((err) => toast(err.message, 'err')));
  act('New environment', 'variables for a server', 'plus', () => editEnvironment(null));
  act('Import', 'Postman, OpenAPI, Swagger', 'download', () => openImport());
  act('Request from cURL', 'paste a command', 'terminal', () => openImport('curl'));
  act('Run a collection', 'Collection runner', 'play', () => openRunner(cur() && cur().cid, null));
  if (backend && backend.mode === 'local') act('Automation', 'Robot Framework projects', 'robot', showAutomation);
  const section = (name) => () => document.dispatchEvent(new CustomEvent('apiman:section', { detail: name }));
  if (backend && backend.mode === 'local') act('Mock servers', 'serve a collection\'s saved examples on a local port', 'server', section('mocks'));
  if (backend && backend.mode === 'local') act('Docs', 'an HTML page for a collection, to publish', 'doc', section('docs'));
  act('Switch theme', effectiveTheme() === 'dark' ? 'to light' : 'to dark', 'contrast', () => $('#btnTheme').click());
  act(state.settings.sideHidden ? 'Show sidebar' : 'Hide sidebar', `${MOD} B`, 'sidebar', toggleSidebar);
  if (backend && backend.mode === 'local') {
    act('Open a GitHub or GitLab repository', 'clone it and work in it', 'branch', openRepo);
    act('Sync', 'fetch, merge, push the current branch', 'refresh', syncNow);
    act('GitHub and GitLab accounts', 'sign in, servers, auto-pull', 'user', openAccounts);
    act('Connect an AI app', 'Claude, Cursor and others work in ApiMan (MCP)', 'robot', () => openAi('apps'));
    act('AI models', 'providers, keys, what may be sent', 'robot', () => openAi('models'));
    act('Check for updates', 'the desktop app', 'update', checkForUpdates);
  }
  act('Settings', 'appearance, requests, data folder', 'gear', () => openSettings());

  const KINDS = [['all', 'All'], ['request', 'Requests'], ['environment', 'Environments'], ['action', 'Actions']];
  const GROUPS = [['request', 'Requests'], ['environment', 'Environments'], ['action', 'Actions']];
  let kind = 'all', sel = 0, shown = [];
  const list = h('div', { class: 'pal-list', role: 'listbox', id: 'palList', 'aria-label': 'Results' });
  const input = ui.input({ type: 'search', bare: true, id: 'palInput', placeholder: 'Search requests, environments, actions', 'aria-label': 'Search',
    'aria-controls': 'palList', autocomplete: 'off', spellcheck: 'false', onInput: () => { sel = 0; draw(); } });
  const chips = h('div', { class: 'pal-chips' });
  const drawChips = () => chips.replaceChildren(...KINDS.map(([k, l]) => ui.button({ label: l, variant: 'ghost', size: 'small', pressed: k === kind,
    onClick: () => { kind = k; sel = 0; drawChips(); draw(); input.focus(); } })), h('span', { class: 'pal-hint' }, 'Type ', ui.kbd('>'), ' for actions'));
  const marked = (text, q) => {
    const i = q ? text.toLowerCase().indexOf(q) : -1;
    return i < 0 ? [text] : [text.slice(0, i), h('b', null, text.slice(i, i + q.length)), text.slice(i + q.length)];
  };
  const kb = ui.kbd;
  const choose = (e, andSend = false) => { dlg.close(); e.run(andSend); };
  const highlight = () => {
    $$('.pal-item', list).forEach((el, i) => { el.classList.toggle('on', i === sel); el.setAttribute('aria-selected', String(i === sel)); });
    const on = list.querySelector('.pal-item.on');
    if (on) { on.scrollIntoView({ block: 'nearest' }); input.setAttribute('aria-activedescendant', on.id); }
  };
  function draw() {
    const raw = input.value.trim().toLowerCase();
    const onlyActions = raw.startsWith('>'); // ">" first: actions only, as in an editor's command palette
    const q = onlyActions ? raw.slice(1).trim() : raw;
    let found = entries.filter((e) => (onlyActions ? e.kind === 'action' : kind === 'all' || e.kind === kind) && (!q || `${e.label} ${e.kind === 'request' ? e.method : e.sub}`.toLowerCase().includes(q)));
    if (!q && !onlyActions && kind === 'all') found = [...found.filter((e) => e.kind === 'request').slice(0, 6), ...found.filter((e) => e.kind !== 'request')];
    shown = GROUPS.flatMap(([k]) => found.filter((e) => e.kind === k)); // the order they are drawn in
    sel = Math.max(0, Math.min(sel, shown.length - 1));
    const rows = [];
    let n = 0;
    for (const [k, title] of GROUPS) {
      const items = shown.filter((e) => e.kind === k);
      if (!items.length) continue;
      rows.push(h('div', { class: 'pal-group', role: 'presentation' }, title));
      for (const e of items) {
        const i = n++;
        rows.push(h('div', { class: 'pal-item', role: 'option', id: `pal-${i}`, 'aria-selected': 'false',
          onclick: () => choose(e), onmousemove: () => { if (sel !== i) { sel = i; highlight(); } } },
          e.method ? ui.method(e.method) : h('span', { class: 'pal-ico' }, icon(e.icon || 'layers')),
          h('span', { class: 'pal-name' }, ...marked(e.label, q)),
          e.sub ? h('span', { class: 'pal-sub' }, e.sub) : null,
          h('span', { class: 'pal-keys' }, ...(e.kind === 'request' ? ['Open ', kb('↵'), ' Send ', kb(MOD), ' ', kb('↵')] : ['Run ', kb('↵')]))));
      }
    }
    list.replaceChildren(...(rows.length ? rows : [ui.empty(h('p', null, `Nothing matches "${input.value.trim()}".`))]));
    highlight();
  }
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { e.preventDefault(); dlg.close(); return; } // a search field would only clear itself
    if (e.key === 'ArrowDown') { e.preventDefault(); sel = Math.min(shown.length - 1, sel + 1); highlight(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); sel = Math.max(0, sel - 1); highlight(); }
    else if (e.key === 'Enter') { e.preventDefault(); if (shown[sel]) choose(shown[sel], (e.metaKey || e.ctrlKey) && shown[sel].kind === 'request'); }
    else if (e.key === 'Tab') { e.preventDefault(); const i = KINDS.findIndex(([k]) => k === kind); kind = KINDS[(i + (e.shiftKey ? KINDS.length - 1 : 1)) % KINDS.length][0]; sel = 0; drawChips(); draw(); }
  });
  dlg.replaceChildren(
    h('label', { class: 'pal-search' }, icon('search'), input, kb('Esc')),
    chips, list,
    h('div', { class: 'pal-foot' },
      h('span', null, kb('↑'), ' ', kb('↓'), ' move'), h('span', null, kb('↵'), ' open'), h('span', null, kb(MOD), ' ', kb('↵'), ' send'), h('span', null, kb('Tab'), ' filter')));
  drawChips();
  draw();
  dlg.showModal();
  if (!dlg.dataset.clickAway) { dlg.dataset.clickAway = '1'; closeOnClickAway(dlg); } // a click outside closes it, like Esc
  input.focus();
}
