// The request editor: tabs row, URL bar, params, headers, auth, body and scripts panes.
import { $, $$, MOD, h, icon, refreshEditors } from './dom.js';
import { cx, fmtSize } from './util.js';
import { toast, ui } from './ui.js';
import { backend, scopesFor, state } from './state.js';
import { entryFolder } from './storage.js';
import { applyPathVars, countRequests, locate, syncPathVars, withQuery } from './model.js';
import { VAR_RE, dynamicVar, dynamicVarNow, merged, resolvePreview, varCycle } from './vars.js';
import { effectiveAuth } from './execute.js';
import { oauthFields } from './oauth.js';
import { closeTab, cur, markDirty, newTab, openTab, persistTabs, setSide } from './tabs.js';
import { historyRow, labelWithFolder, openCategory, renderSidebar, toggleCollection } from './sidebar.js';
import { showMenu } from './menus.js';
import { openFind, renderMarkdown, renderResponse } from './response.js';
import { isWsUrl } from './ws.js';
import { linkLabels } from './dialog.js';
import { openImport } from './importer.js';
import { parseCurl } from './curl.js';

// =====================================================================================================
// Rendering: tabs, editor, response
// =====================================================================================================
export function renderAll() {
  renderSidebar();
  renderTabs();
  renderEditor();
}

export function renderTabs() {
  const strip = $('#tabstrip');
  strip.replaceChildren(
    ...state.tabs.map((t, i) => {
      const cable = { GET: '--get', POST: '--post', PUT: '--put', PATCH: '--patch', DELETE: '--delete' }[t.ed.method] || '--other';
      return h('div', {
        class: `rtab${i === state.active ? ' on' : ''}${t.preview ? ' preview' : ''}`, role: 'tab', tabindex: '0', 'aria-selected': String(i === state.active),
        ondblclick: () => { if (t.preview) { t.preview = false; persistTabs(); renderAll(); } }, // keep a preview tab
        style: `--cable: var(${cable})`, title: `${t.ed.name}${t.ed.url ? `\n${t.ed.method} ${t.ed.url}` : ''}`,
        onclick: () => { state.active = i; persistTabs(); renderAll(); },
        onauxclick: (e) => { if (e.button === 1) closeTab(i); },
        onkeydown: (e) => { if (e.key === 'Enter') { state.active = i; renderAll(); } },
      },
        ui.method(t.ed.method),
        h('span', { class: 'tname' }, t.ed.name),
        ui.dot({ tone: 'warn', off: !t.dirty, label: t.dirty ? 'Unsaved changes' : null }),
        ui.iconButton('x', `Close ${t.ed.name}`, () => closeTab(i), { size: 'small', cls: 'x', stop: true, tabindex: i === state.active ? '0' : '-1' }));
    }),
    ui.iconButton('plus', 'New request tab', () => { openTab(newTab()); $('#url').focus(); }, { cls: 'newtab' }),
    ui.iconButton('chevron', 'All open tabs', (e) => { const strip = $('#tabstrip'), keep = strip.scrollLeft; requestAnimationFrame(() => { strip.scrollLeft = keep; }); showMenu(e.currentTarget, state.tabs.map((t, i) => ({
      label: h('span', { class: 'mi-tab' }, ui.method(t.ed.method), h('span', { class: 'mi-name' }, t.ed.name, t.dirty ? ui.dot({ tone: 'warn', label: 'unsaved' }) : null),
        h('span', { class: 'mi-sub' }, (t.ed.url || '').replace(/^[a-z]+:\/\//i, '') || 'no URL yet')),
      current: i === state.active,
      onClick: () => { state.active = i; persistTabs(); renderAll(); requestAnimationFrame(() => $('#tabstrip .rtab.on')?.focus()); },
    }))); }, { cls: 'newtab alltabs', 'aria-haspopup': 'menu', 'aria-expanded': 'false' }));
  const on = strip.querySelector('.rtab.on');
  if (on) on.scrollIntoView({ block: 'nearest', inline: 'nearest' });
}

function renderWelcome() {
  const hasData = state.colList.length > 0 || state.history.length > 0;
  const where = backend && (backend.mode === 'local' || backend.dir) ? 'on this computer' : 'in this browser';
  const kbd = ui.kbd;
  const cols = [];
  if (state.history.length) {
    const seen = new Set();
    const recent = state.history.filter((e) => { const k = `${e.method} ${e.url}`; if (seen.has(k)) return false; seen.add(k); return true; }).slice(0, 8);
    cols.push(h('section', null, h('span', { class: 'label' }, 'Recent requests'), ...recent.map(historyRow)));
  }
  if (state.colList.length) {
    cols.push(h('section', null, h('span', { class: 'label' }, 'Collections'), ...state.colList.map((c) => h('div', {
      class: 'row', tabindex: '0', role: 'button', title: c.id,
      onclick: () => { state.view = 'collections'; setSide(true); openCategory(entryFolder(c)); if (!state.open.has(c.id)) toggleCollection(c.id); else renderSidebar(); },
      onkeydown: (e) => { if (e.key === 'Enter') e.currentTarget.click(); },
    },
      h('span', { class: 'folder-ico' }, icon('folder')),
      h('span', { class: 'name' }, labelWithFolder(c)),
      state.cols[c.id] ? h('span', { class: 'sub' }, `${countRequests(state.cols[c.id].item)} requests`) : null))));
  }
  const local = backend && backend.mode === 'local';
  const canPickFolder = !local && !!window.showDirectoryPicker;
  const curl = ui.input({ code: true, id: 'welcomeCurl', placeholder: 'curl -X POST https://api.example.com/login -d \'{"email":"…"}\'', 'aria-label': 'cURL command', spellcheck: 'false', autocomplete: 'off' });
  const openCurl = () => {
    if (!curl.value.trim()) { openImport('curl'); return; }
    try { openTab(newTab({ ed: parseCurl(curl.value), dirty: true })); toast('Imported from cURL', 'ok'); } catch (e) { toast(e.message, 'err'); }
  };
  curl.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); openCurl(); } });
  $('#welcomeInner').replaceChildren(
    h('h1', null, hasData ? 'Your APIs and their tests, in one folder you own.' : 'Send your first request'),
    h('p', null, hasData
      ? 'Pick up where you left off, start something new, or bring in what you already have.'
      : `Paste a URL, import a Postman collection or an OpenAPI spec, or start from a cURL command. Everything stays ${where}.`),
    h('div', { class: 'cards' },
      local && !state.colList.length ? ui.actionCard({ icon: 'play', title: 'Try the demo', text: 'A made-up shop API on this computer, with requests, tests and Robot Framework tests ready to run.', 'data-act': 'demo' }) : null,
      local ? ui.actionCard({ icon: 'compare', title: 'Open a GitHub or GitLab repo', text: 'Sign in once, pick a repository and work on your team\'s collections. Sync pushes and pulls.', 'data-act': 'open-repo' }) : null,
      ui.actionCard({ icon: 'plus', title: 'New request', text: 'Start from a URL, send it, then save it to a collection.', 'data-act': 'new-request' }),
      ui.actionCard({ icon: 'download', title: 'Import', text: 'Postman collections and environments, OpenAPI 3 or Swagger 2.', 'data-act': 'import' }),
      local ? ui.actionCard({ icon: 'robot', title: 'Run Robot Framework tests', text: 'Each test, keyword and HTTP call as it runs, with the browser live beside the steps.', 'data-act': 'automation' }) : null,
      local ? ui.actionCard({ icon: 'folder', title: 'Data folder', text: 'Collections, environments and Robot projects, in subfolders too.', 'data-act': 'folder' })
        : canPickFolder ? ui.actionCard({ icon: 'folder', title: 'Open a folder', text: 'Keep your data in a folder on this computer, ready for git.', 'data-act': 'folder' }) : null,
      local ? null : ui.actionCard({ icon: 'play', title: 'Run a collection', text: 'Every request in order, with tests and a report.', 'data-act': 'runner' })),
    h('div', { class: 'field' }, h('label', { for: 'welcomeCurl' }, 'Or paste a cURL command'),
      h('div', { class: 'field-row' }, curl, ui.button({ label: 'Open as request', variant: 'primary', 'data-act': 'open-curl', onClick: openCurl }))),
    h('p', { class: 'hint shortcuts' }, h('span', null, kbd(MOD), ' ', kbd('K'), ' search everything, ', kbd('/'), ' filter requests, ', kbd(MOD), ' ', kbd('Enter'), ' send, ', kbd(MOD), ' ', kbd('S'), ' save, ', kbd(MOD), ' ', kbd('B'), ' sidebar')),
    ...(cols.length ? [h('div', { class: 'welcome-cols' }, ...cols)] : [])); // replaceChildren would print a null as "null"
}

export function renderEditor() {
  const t = cur();
  $('#welcome').hidden = !!t;
  $('#editor').hidden = !t;
  if (!t) { renderWelcome(); return; }
  const ed = t.ed;
  $('#reqName').value = ed.name;
  const sel = $('#method');
  if (![...sel.options].some((o) => o.value === ed.method)) sel.append(h('option', { value: ed.method }, ed.method));
  sel.value = ed.method;
  $('#reqbar').dataset.method = ed.method;
  if ($('#url').value !== ed.url) $('#url').value = ed.url;
  $('#dirtyDot').hidden = !t.dirty;
  renderCrumb();
  renderResolved();
  switchPane('#reqTabs', t.reqTab);
  renderParams();
  renderAuth();
  renderHeaders();
  renderBody();
  renderScripts();
  $('#docsText').value = ed.docs;
  if (!$('#docsPreview').hidden) $('#docsPreview').replaceChildren(...renderMarkdown(ed.docs));
  renderCounts();
  renderResponse();
}

function renderCrumb() {
  const t = cur();
  const crumb = $('#crumb');
  if (!t || !t.cid || !state.cols[t.cid]) { crumb.textContent = 'Unsaved request'; return; }
  const col = state.cols[t.cid];
  const loc = locate(col, t.itemId);
  crumb.textContent = [col.info.name, ...(loc ? loc.parents.map((f) => f.name) : [])].join(' › ') + ' ›';
}

/** Colour {{variables}} in the URL field: defined ones in the accent, undefined ones red with a wavy underline. */
function renderUrlHl() {
  const hl = $('#urlHl'), inp = $('#url');
  if (!hl) return;
  const t = cur(), text = inp.value, parts = [];
  const vars = t && text.includes('{{') ? merged(scopesFor(t.cid)) : {};
  let last = 0;
  for (const m of text.matchAll(VAR_RE)) {
    parts.push(text.slice(last, m.index));
    const ok = Object.hasOwn(vars, m[1]) || dynamicVar(m[1]) !== undefined;
    parts.push(h('span', { class: ok ? 'v' : 'v err' }, m[0]));
    last = m.index + m[0].length;
  }
  parts.push(text.slice(last), ' ');
  hl.replaceChildren(...parts);
  hl.scrollLeft = inp.scrollLeft;
}
export function renderResolved() {
  renderUrlHl();
  { const t0 = cur(); if (t0 && !t0.sending) $('#btnSend').textContent = (t0.ws && t0.ws.state !== 'closed') ? 'Disconnect' : isWsUrl(t0.ed.url) ? 'Connect' : 'Send'; }
  requestAnimationFrame(() => { const el = $('#resolved'); if (el) el.title = el.textContent; });
  const t = cur();
  const el = $('#resolved');
  // The line always keeps its height, so the panes below never jump while you type.
  if (!t || !(t.ed.url.includes('{{') || (t.ed.pathVars || []).some((v) => v.value))) { el.replaceChildren(); return; }
  const vars = merged(scopesFor(t.cid));
  const parts = [];
  let last = 0;
  const shown = applyPathVars(t.ed.url, t.ed.pathVars, (x) => x); // fill :id path variables for display
  for (const m of shown.matchAll(VAR_RE)) {
    parts.push(shown.slice(last, m.index));
    const loop = varCycle(m[1], vars);
    const v = Object.hasOwn(vars, m[1]) ? resolvePreview(vars[m[1]], vars) : dynamicVarNow(m[1]);
    parts.push(loop ? h('span', { class: 'err', title: `Refers to itself: ${loop.join(' → ')}` }, m[0])
      : v === undefined ? h('span', { class: 'err', title: 'Not defined in the environment, collection or Globals' }, m[0])
        : (m[1].startsWith('$') ? `‹${m[1]}›` : v));
    last = m.index + m[0].length;
  }
  parts.push(shown.slice(last));
  el.replaceChildren(h('span', null, 'Sends to ', h('span', { class: 'mono' }, ...parts)));
}

export function renderCounts() {
  const t = cur();
  if (!t) return;
  const ed = t.ed;
  const n = (x) => (x ? String(x) : '');
  $('#cntParams').textContent = n(ed.params.filter((p) => !p.disabled && p.key).length);
  $('#cntHeaders').textContent = n(ed.headers.filter((p) => !p.disabled && p.key).length);
  // Numbers count things; a dot means "configured".
  const a = ed.auth;
  const authSet = (a.type === 'bearer' && a.token) || (a.type === 'basic' && (a.username || a.password)) || (a.type === 'apikey' && a.key);
  setDot('#cntAuth', !!authSet);
  setDot('#cntDocs', !!(ed.docs || '').trim());
  const b = ed.body;
  const hasBody = (b.mode === 'raw' && b.raw.trim()) || (b.mode === 'urlencoded' && b.urlencoded.some((r) => r.key))
    || (b.mode === 'formdata' && b.formdata.some((r) => r.key)) || (b.mode === 'file' && (b.fileObj || b.fileSrc))
    || (b.mode === 'graphql' && b.gqlQuery.trim()) || b.mode === 'unsupported';
  setDot('#cntBody', !!hasBody);
  const hasScript = !!(ed.pre.trim() || ed.test.trim());
  setDot('#cntScripts', hasScript);
}

/** A "configured" dot that always takes the same space, so tabs never shift when it appears. */
/** A tab's "has content" indicator: a muted Dot, absent (no reserved gap) when there's nothing set. */
function setDot(sel, on) {
  const el = $(sel);
  el.className = 'dot muted';
  el.hidden = !on;
  el.textContent = on ? 'set' : 'not set';
}

export function switchPane(tabsSel, name) {
  const tabs = $(tabsSel);
  $$('.tab', tabs).forEach((b) => { const on = b.dataset.tab === name; b.classList.toggle('on', on); b.setAttribute('aria-selected', String(on)); if (on) b.scrollIntoView({ block: 'nearest', inline: 'nearest' }); });
  $$(':scope > .pane', tabs.parentElement).forEach((p) => { p.hidden = p.dataset.pane !== name; if (!p.hidden) refreshEditors(p); });
}

// ---------- key/value table ----------
/**
 * Postman-style table: always one empty row at the end; typing in it creates a new row.
 * opts: { onChange, placeholders, secret (type column default/secret), file (type column text/file), enabledKey }
 */
export function kvTable(container, rows, opts = {}) {
  const onChange = opts.onChange || (() => {});
  const ph = opts.placeholders || ['Key', 'Value'];
  const render = (focus) => {
    const head = h('tr', null, h('th', { class: 'chk' }), h('th', null, ph[0]), h('th', null, ph[1]),
      opts.secret || opts.file ? h('th', { class: 'type' }, 'Type') : null, h('th', { class: 'act' }));
    const body = rows.map((r, i) => rowEl(r, i));
    body.push(rowEl(null, rows.length));
    container.replaceChildren(h('table', { class: 'kv' }, h('thead', null, head), h('tbody', null, body)));
    if (focus) {
      const el = container.querySelector(`tr[data-i="${focus.i}"] [data-col="${focus.col}"]`);
      if (el) { el.focus(); if (el.setSelectionRange) el.setSelectionRange(el.value.length, el.value.length); }
    }
  };
  const rowEl = (r, i) => {
    const ghost = !r;
    const row = r || { key: '', value: '', disabled: false };
    const promote = (col, v) => {
      const nr = { key: '', value: '', disabled: false, ...(opts.file ? { type: 'text', file: null, src: '' } : {}), ...(opts.secret ? { type: 'default' } : {}) };
      nr[col] = v;
      rows.push(nr);
      onChange();
      render({ i, col });
    };
    const secret = opts.secret && row.type === 'secret';
    const input = (col, placeholder) => ui.input({
      type: col === 'value' && secret && !row.reveal ? 'password' : 'text', bare: true, code: true, value: row[col] ?? '', placeholder: ghost ? placeholder : '',
      spellcheck: 'false', autocomplete: 'off', 'data-col': col, 'aria-label': placeholder,
      onInput: (e) => { if (ghost) promote(col, e.target.value); else { row[col] = e.target.value; onChange(); } },
    });
    let valueCell;
    if (opts.file && row.type === 'file' && !ghost) {
      const pick = ui.input({ type: 'file', hidden: true, onchange: (e) => { row.file = e.target.files[0] || null; row.src = row.file ? row.file.name : row.src; onChange(); render(); } });
      valueCell = h('td', null, h('div', { class: 'file-pick' },
        ui.button({ label: row.file ? 'Change file' : 'Choose file', size: 'small', onClick: () => pick.click() }),
        h('span', { class: 'fname' }, row.file ? `${row.file.name} (${fmtSize(row.file.size)})` : row.src ? `${row.src}: choose it again to send` : 'No file chosen'),
        pick));
    } else valueCell = h('td', null, input('value', ph[1]));
    const typeCell = opts.secret || opts.file ? h('td', { class: 'type' }, ghost ? null : ui.select(opts.secret ? [['default', 'Default'], ['secret', 'Secret']] : [['text', 'Text'], ['file', 'File']],
      { value: row.type || (opts.secret ? 'default' : 'text'), bare: true, 'aria-label': 'Type', onChange: (e) => { row.type = e.target.value; onChange(); render(); } })) : null;
    return h('tr', { 'data-i': i, class: cx(ghost && 'ghost', row.disabled && 'off') || null },
      h('td', { class: 'chk' }, ghost ? null : ui.input({ type: 'checkbox', checked: !row.disabled, title: 'Enabled', 'aria-label': 'Enabled',
        onchange: (e) => { row.disabled = !e.target.checked; onChange(); render(); } })),
      h('td', null, input('key', `Add ${ph[0].toLowerCase()}`)), // the column head names it; the empty row says what typing there does
      valueCell,
      typeCell,
      h('td', { class: 'act' }, ghost ? null : [
        secret ? ui.iconButton(row.reveal ? 'eyeOff' : 'eye', row.reveal ? 'Hide value' : 'Show value', () => { row.reveal = !row.reveal; render(); }, { size: 'small' }) : null,
        ui.iconButton('trash', 'Remove row', () => { rows.splice(i, 1); onChange(); render(); }, { size: 'small' }),
      ]));
  };
  render();
}

// ---------- request panes ----------
export function renderParams() {
  const t = cur();
  t.ed.pathVars = syncPathVars(t.ed.url, t.ed.pathVars || []);
  const pv = $('#pathVarsKv');
  if (!t.ed.pathVars.length) pv.replaceChildren();
  else {
    pv.replaceChildren(ui.sectionHead('Path variables'),
      h('table', { class: 'kv' }, h('thead', null, h('tr', null, h('th', { class: 'chk' }), h('th', null, 'Path variable'), h('th', null, 'Value'), h('th', { class: 'act' }))),
        h('tbody', null, t.ed.pathVars.map((v) => h('tr', null,
          h('td', { class: 'chk' }),
          h('td', null, ui.input({ bare: true, code: true, value: `:${v.key}`, readonly: true, tabindex: '-1', 'aria-label': 'Path variable' })),
          h('td', null, ui.input({ bare: true, code: true, value: v.value, placeholder: 'Value', spellcheck: 'false', 'aria-label': `Value for :${v.key}`,
            onInput: (e) => { v.value = e.target.value; markDirty(); } })),
          h('td', { class: 'act' }))))));
  }
  kvTable($('#paramsKv'), t.ed.params, {
    placeholders: ['Query parameter', 'Value'],
    onChange: () => {
      t.ed.url = withQuery(t.ed.url, t.ed.params);
      $('#url').value = t.ed.url;
      renderResolved();
      renderCounts();
      markDirty();
    },
  });
}

function renderHeaders() {
  const t = cur();
  kvTable($('#headersKv'), t.ed.headers, { placeholders: ['Header', 'Value'], onChange: () => { renderCounts(); markDirty(); } });
}

/** Shared auth form, used for requests, folders and collections. */
export function authForm(model, { allowInherit, inheritText, onChange, vars = () => merged(scopesFor(cur() && cur().cid)), owner = () => (cur() && cur().cid) || '' }) {
  const wrap = h('div');
  const draw = () => {
    const field = (label, key, { secret, placeholder } = {}) => {
      let reveal = false;
      const input = ui.input({ type: secret ? 'password' : 'text', value: model[key] || '', placeholder: placeholder || '', spellcheck: 'false', autocomplete: 'off',
        onInput: (e) => { model[key] = e.target.value; onChange(); } });
      return ui.field(label, secret ? ui.secretField(input, ui.iconButton('eye', 'Show or hide', (e) => { reveal = !reveal; input.type = reveal ? 'text' : 'password'; e.currentTarget.replaceChildren(icon(reveal ? 'eyeOff' : 'eye')); })) : input);
    };
    const types = [...(allowInherit ? [['inherit', 'Inherit from parent']] : []), ['noauth', 'No auth'], ['bearer', 'Bearer token'], ['basic', 'Basic auth'], ['apikey', 'API key'], ['oauth2', 'OAuth 2.0']];
    if (model.type === 'unsupported') types.push(['unsupported', `${model.raw.type} (not supported)`]);
    const sel = ui.select(types, { value: model.type, 'aria-label': 'Auth type', onChange: (e) => {
      const type = e.target.value;
      for (const k of Object.keys(model)) delete model[k];
      Object.assign(model, { type }, type === 'apikey' ? { in: 'header', key: '', value: '' } : {},
        type === 'oauth2' ? { grant: 'authorization_code', pkce: true, clientAuth: 'header', headerPrefix: 'Bearer' } : {});
      onChange();
      draw();
    } });
    const kids = [ui.field('Type', sel, { narrow: true })];
    if (model.type === 'inherit') kids.push(ui.note(inheritText ? inheritText() : 'Uses the auth of the folder or collection this request is saved in.'));
    if (model.type === 'noauth') kids.push(ui.hint('No Authorization header is added.'));
    if (model.type === 'bearer') kids.push(field('Token', 'token', { secret: true, placeholder: 'eyJhbGciOi… or {{token}}' }));
    if (model.type === 'basic') kids.push(h('div', { class: 'grid-2' }, field('Username', 'username'), field('Password', 'password', { secret: true })));
    if (model.type === 'apikey') {
      kids.push(h('div', { class: 'grid-2' }, field('Key', 'key', { placeholder: 'X-Api-Key' }), field('Value', 'value', { secret: true, placeholder: '{{apiKey}}' })));
      kids.push(ui.field('Add to', ui.select([['header', 'Header'], ['query', 'Query parameter']], { value: model.in === 'query' ? 'query' : 'header', onChange: (e) => { model.in = e.target.value; onChange(); } }), { narrow: true }));
    }
    if (model.type === 'oauth2') kids.push(oauthFields(model, field, onChange, vars, owner));
    if (model.type === 'unsupported') kids.push(ui.note(`The "${model.raw.type}" auth from Postman isn't supported yet. It stays in the file unchanged but isn't sent. Pick another type to replace it.`, 'warn'));
    if (['bearer', 'basic', 'apikey'].includes(model.type)) kids.push(ui.hint('Tip: keep secrets in an environment as Secret variables and reference them like {{token}}.'));
    wrap.replaceChildren(...kids);
    linkLabels(wrap);
  };
  draw();
  return wrap;
}

export function renderAuth() {
  const t = cur();
  if (!t) return;
  $('#authEditor').replaceChildren(authForm(t.ed.auth, {
    allowInherit: true,
    inheritText: () => {
      const { auth, from } = effectiveAuth({ auth: { type: 'inherit' } }, t.cid, t.itemId);
      if (!t.cid) return 'This request isn\'t saved in a collection yet, so there is nothing to inherit. Save it, or pick an auth type here.';
      const label = { noauth: 'no auth', bearer: 'a Bearer token', basic: 'Basic auth', apikey: 'an API key', oauth2: 'OAuth 2.0' }[auth.type] || auth.type;
      return `Inherits ${label} from ${from}. Change it in the collection or folder settings.`;
    },
    onChange: () => { renderCounts(); markDirty(); },
  }));
}

const BODY_MODES = [['none', 'None'], ['raw', 'Raw'], ['formdata', 'Form'], ['urlencoded', 'URL-encoded'], ['file', 'Binary'], ['graphql', 'GraphQL']];

export function renderBody() {
  const t = cur();
  const b = t.ed.body;
  ui.seg(BODY_MODES, b.mode, (m) => { b.mode = m; renderBody(); renderCounts(); markDirty(); }, { into: $('#bodyModes') });
  const extras = [];
  if (b.mode === 'raw') {
    extras.push(ui.select([['json', 'JSON'], ['text', 'Text'], ['xml', 'XML'], ['html', 'HTML'], ['javascript', 'JavaScript']],
      { value: b.lang, size: 'small', 'aria-label': 'Raw format', onChange: (e) => { b.lang = e.target.value; markDirty(); renderBody(); } }));
  }
  if (b.mode === 'raw' && b.lang === 'json') extras.push(ui.button({ label: 'Beautify', variant: 'ghost', size: 'small', onClick: () => {
    try { b.raw = JSON.stringify(JSON.parse(b.raw), null, Number(state.settings.tabSize) || 2); renderBody(); markDirty(); } catch (e) { toast(`Not valid JSON: ${e.message}`, 'err'); }
  } }));
  $('#bodyExtras').replaceChildren(...extras);

  const box = $('#bodyEditor');
  if (b.mode === 'none') box.replaceChildren(ui.emptyPane({ title: 'No body', text: 'Pick a body type above to send one.' }));
  else if (b.mode === 'raw') {
    box.replaceChildren(codeEditor({ value: b.raw, mode: b.lang, fold: b.lang !== 'text', label: 'Request body', wrap: state.settings.wrap !== false, placeholder: b.lang === 'json' ? '{ "name": "{{$randomFirstName}}" }' : 'Request body',
      onChange: (v) => { b.raw = v; renderCounts(); markDirty(); } }));
  }
  else if (b.mode === 'urlencoded') { box.replaceChildren(); kvTable(box, b.urlencoded, { onChange: markDirty }); }
  else if (b.mode === 'formdata') { box.replaceChildren(); kvTable(box, b.formdata, { file: true, onChange: markDirty }); }
  else if (b.mode === 'file') {
    const pick = ui.input({ type: 'file', hidden: true, onchange: (e) => { b.fileObj = e.target.files[0] || null; if (b.fileObj) b.fileSrc = b.fileObj.name; markDirty(); renderBody(); } });
    box.replaceChildren(h('div', { class: 'empty-state drop' },
      h('p', null, b.fileObj ? `${b.fileObj.name} (${fmtSize(b.fileObj.size)})` : b.fileSrc ? `${b.fileSrc}: choose it again to send (files aren't stored)` : 'Send a file as the raw request body.'),
      ui.button({ label: b.fileObj ? 'Change file' : 'Choose file', size: 'small', onClick: () => pick.click() }), pick));
  } else if (b.mode === 'graphql') {
    box.replaceChildren(
      ui.field('Query', codeEditor({ value: b.gqlQuery, mode: 'graphql', label: 'GraphQL query', placeholder: 'query { users { id name } }', onChange: (v) => { b.gqlQuery = v; renderCounts(); markDirty(); } }), { grow: true }),
      ui.field('Variables (JSON)', codeEditor({ value: b.gqlVars, mode: 'json', label: 'GraphQL variables', placeholder: '{ "id": 1 }', cls: 'short', onChange: (v) => { b.gqlVars = v; markDirty(); } })));
  } else box.replaceChildren(ui.note(`The "${b.unsupported.mode}" body from Postman isn't supported. It's kept in the file but not sent. Pick another body type to replace it.`, 'warn'));
  const m = t.ed.method;
  if (b.mode !== 'none' && (m === 'HEAD' || m === 'GET')) {
    box.append(ui.note(m === 'HEAD' ? 'HEAD requests never carry a body: this one is left out.'
      : backend.mode === 'local' ? 'Sent with GET, like Postman does. Some servers ignore a GET body (Elasticsearch reads it).'
        : 'Browsers can\'t send a body with GET: it is left out here. Run ApiMan locally to send it.', m === 'HEAD' || backend.mode !== 'local' ? 'warn' : 'muted'));
  }
}

export const CM_MODES = {
  json: { name: 'javascript', json: true }, javascript: 'javascript', xml: 'xml', html: 'htmlmixed', text: null,
  graphql: 'javascript', shell: 'shell', python: 'python', java: 'text/x-java', go: 'text/x-go', powershell: 'shell',
};
/**
 * A code editor with line numbers, syntax colours, bracket matching, search (Cmd/Ctrl+F) and, when `fold`
 * is set, collapsible JSON/XML blocks. Tab indents; Esc leaves the editor so keyboard users are never trapped.
 */
export function codeEditor({ value = '', mode = 'text', readOnly = false, onChange, placeholder = '', fold = false, label = 'Code', wrap = false, cls = '' }) {
  const host = h('div', { class: `code-editor ${readOnly ? 'readonly' : ''} ${cls}` });
  if (!window.CodeMirror) {
    const ta = h(readOnly ? 'pre' : 'textarea', readOnly ? { class: 'out' } : { class: 'code', spellcheck: 'false', wrap: 'off', placeholder, 'aria-label': label, value, oninput: (e) => onChange && onChange(e.target.value) }, readOnly ? value : null);
    host.append(ta);
    return host;
  }
  const tab = Number(state.settings.tabSize) || 2;
  const cm = CodeMirror(host, {
    value: String(value ?? ''), mode: CM_MODES[mode] ?? null, readOnly, lineNumbers: true, lineWrapping: wrap,
    tabSize: tab, indentUnit: tab, indentWithTabs: false, matchBrackets: true, autoCloseBrackets: !readOnly,
    styleActiveLine: !readOnly, foldGutter: fold, foldOptions: { widget: '…', minFoldSize: 1 }, gutters: fold ? ['CodeMirror-linenumbers', 'CodeMirror-foldgutter'] : ['CodeMirror-linenumbers'],
    placeholder, viewportMargin: 30, screenReaderLabel: label, cursorBlinkRate: readOnly ? -1 : 530,
    extraKeys: {
      // Read-only viewers let Tab move on to the next control instead of trapping keyboard focus.
      Tab: readOnly ? false : (c) => (c.somethingSelected() ? c.indentSelection('add') : c.replaceSelection(' '.repeat(c.getOption('indentUnit')), 'end')),
      'Shift-Tab': readOnly ? false : (c) => c.indentSelection('subtract'),
      'Cmd-F': cls.includes('fill') ? () => openFind() : 'findPersistent', 'Ctrl-F': cls.includes('fill') ? () => openFind() : 'findPersistent',
      Esc: (c) => { const d = host.closest('dialog'); c.getInputField().blur(); (d || document.body).focus(); },
    },
  });
  if (onChange) cm.on('change', (c, ch) => { if (ch.origin !== 'setValue') onChange(c.getValue()); });
  cm.on('renderLine', (c, line, el) => { // wrapped continuation lines line up under their first character
    if (!c.getOption('lineWrapping')) return;
    const off = CodeMirror.countColumn(line.text, null, c.getOption('tabSize')) * c.defaultCharWidth();
    if (!off) return;
    el.style.textIndent = `-${off}px`;
    el.style.paddingLeft = `${12 + off}px`;
  });
  host.cm = cm;
  requestAnimationFrame(() => cm.refresh());
  return host;
}

function tabIndent(e) {
  if (e.key !== 'Tab' || e.shiftKey) return; // Shift+Tab still moves focus, so keyboard users are never trapped
  e.preventDefault();
  const ta = e.target;
  const { selectionStart: s, selectionEnd: en } = ta;
  ta.setRangeText('  ', s, en, 'end');
  ta.dispatchEvent(new Event('input'));
}

export let scriptEditor = null;
export function renderScripts() {
  const t = cur();
  $$('[data-script]').forEach((c) => { const on = c.dataset.script === t.scriptKind; c.classList.toggle('on', on); c.setAttribute('aria-checked', String(on)); });
  if (!scriptEditor) {
    scriptEditor = codeEditor({ mode: 'javascript', fold: true, label: 'Script', onChange: (v) => { const tt = cur(); tt.ed[tt.scriptKind === 'pre' ? 'pre' : 'test'] = v; renderCounts(); markDirty(); } });
    $('#scriptEditor').replaceChildren(scriptEditor);
  }
  const value = t.scriptKind === 'pre' ? t.ed.pre : t.ed.test;
  const placeholder = t.scriptKind === 'pre' ? '// Runs before the request is sent' : '// Runs after the response arrives, e.g. pm.test(...)';
  if (scriptEditor.cm) {
    if (scriptEditor.cm.getValue() !== value) scriptEditor.cm.setValue(value);
    scriptEditor.cm.setOption('placeholder', placeholder);
    scriptEditor.cm.clearHistory();
  } else {
    const ta = scriptEditor.querySelector('textarea');
    ta.value = value;
    ta.placeholder = placeholder;
  }
}

export const SNIPPETS = {
  pre: [
    ['Set an environment variable', 'pm.environment.set("key", "value");'],
    ['Set a collection variable', 'pm.collectionVariables.set("key", "value");'],
    ['Add a request header', 'pm.request.headers.upsert({ key: "X-Request-Id", value: pm.variables.replaceIn("{{$guid}}") });'],
    ['Log the URL', 'console.log(pm.request.url.toString());'],
  ],
  test: [
    ['Status code is 200', 'pm.test("Status code is 200", () => {\n  pm.response.to.have.status(200);\n});'],
    ['Response time is below 500 ms', 'pm.test("Response time is below 500 ms", () => {\n  pm.expect(pm.response.responseTime).to.be.below(500);\n});'],
    ['Body is JSON with a field', 'pm.test("Body has an id", () => {\n  const body = pm.response.json();\n  pm.expect(body).to.have.property("id");\n});'],
    ['Save a token from the response', 'const body = pm.response.json();\npm.environment.set("token", body.accessToken || body.token);'],
    ['Header is present', 'pm.test("Has Content-Type", () => {\n  pm.response.to.have.header("Content-Type");\n});'],
  ],
};
