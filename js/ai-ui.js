// The AI dialog (local mode): its two tabs, and the question ApiMan asks before an AI app's destructive action.
//   AI apps: connect Claude, Cursor and the others to ApiMan over MCP (backend/mcp, docs/mcp.md).
//   AI models: the model providers ApiMan itself may call, their keys and what may be sent (backend/ai, docs/ai.md).
import { h, icon } from './dom.js';
import { toast, ui } from './ui.js';
import { api } from './storage.js';
import { backend } from './state.js';
import { ask, dlgTabs, openDialog } from './dialog.js';

const copy = async (text, what) => {
  try { await navigator.clipboard.writeText(text); toast(`${what} copied`, 'ok'); } catch { toast('Copying isn\'t allowed here: select the text and copy it.', 'warn'); }
};
/** replaceChildren without the gaps: a null or false child is left out (the DOM would print it as text). */
const put = (el, ...kids) => el.replaceChildren(...kids.flat().filter((k) => k != null && k !== false));
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

// ---------------------------------------------------------------- AI apps (MCP)
/** One AI app as a row: its name, one line, and the one thing to do about it. Its state is the group it is listed under, not a badge. */
function appRow(c, act) {
  if (c.method === 'manual') return ui.panelRow({ title: c.name, text: c.note });
  if (c.method === 'link') return ui.panelRow({ title: c.name, text: c.note, action: ui.button({ label: 'Add', size: 'small', 'aria-label': `Add ApiMan to ${c.name}`, onClick: () => { window.location.href = c.link; } }) });
  if (c.configured && c.upToDate) return ui.panelRow({ title: c.name, text: c.note, action: ui.button({ label: 'Remove', variant: 'ghost', size: 'small', 'aria-label': `Remove ApiMan from ${c.name}`, onClick: () => act(c, 'uninstall') }) });
  if (c.configured) return ui.panelRow({ title: c.name, text: 'Set up for another data folder, or an older ApiMan.', action: ui.button({ label: 'Update', size: 'small', 'aria-label': `Update ApiMan in ${c.name}`, onClick: () => act(c, 'install') }) });
  return ui.panelRow({ title: c.name, text: c.installed || c.available ? 'Not connected to ApiMan yet.' : 'Not seen on this computer.',
    action: ui.button({ label: 'Set up', size: 'small', 'aria-label': `Set ApiMan up in ${c.name}`, onClick: () => act(c, 'install') }) });
}
/** The apps in groups by where they stand, most pressing first; an empty group is left out. */
function appGroups(clients, act) {
  const auto = (c) => c.method !== 'manual' && c.method !== 'link', found = (c) => c.installed || c.available;
  const groups = [
    ['Needs an update', clients.filter((c) => auto(c) && c.configured && !c.upToDate)],
    ['Connected', clients.filter((c) => auto(c) && c.configured && c.upToDate)],
    ['On this computer', clients.filter((c) => auto(c) && !c.configured && found(c))],
    ['Not installed', clients.filter((c) => auto(c) && !c.configured && !found(c))],
    ['Set up another way', clients.filter((c) => !auto(c))],
  ];
  return groups.filter(([, list]) => list.length).flatMap(([label, list]) => [ui.listLabel(label, list.length), ...list.map((c) => appRow(c, act))]);
}

/** The tab's content: built at once, filled when the server answers. */
export function aiAppsPane() {
  const list = h('div');
  const manual = h('div');
  const httpBox = h('div');
  const askBox = ui.check({ label: 'Ask me in ApiMan before anything is deleted, discarded or pushed',
    help: 'The AI app then waits until you allow it in this window. ApiMan must be open for it to ask.', onChange: (e) => setAsk(e.target.checked) });
  let clients = [], info = null, picked = null, transport = 'stdio';

  const setAsk = async (on) => {
    try { info = await api('PUT', '/api/mcp/settings', { askFirst: on }); watchApprovals(info.askFirst); toast(on ? 'ApiMan will ask you first' : 'ApiMan no longer asks first', 'ok'); }
    catch (e) { askBox.input.checked = !on; toast(e.message, 'err'); }
  };
  const act = async (c, what) => {
    if (what === 'uninstall' && !(await ask({ title: `Remove ApiMan from ${c.name}?`, message: `${c.name} can no longer use ApiMan. Its other MCP servers stay as they are.`, ok: 'Remove', danger: true }))) return;
    try {
      const r = await api('POST', `/api/mcp/clients/${c.id}/${what}`, {});
      toast(what === 'install' ? `${c.name} is set up. ${c.note}` : `Removed from ${c.name}`, what === 'install' ? 'ok' : 'muted');
      if (r.backup) toast(`Your earlier file is kept as ${r.backup}`, 'muted');
    } catch (e) { toast(e.message, 'err'); }
    load();
  };
  const drawList = () => {
    const done = clients.filter((c) => c.configured && c.upToDate).length, stale = clients.filter((c) => c.configured && !c.upToDate).length;
    list.replaceChildren(ui.panel({ title: 'AI apps', sub: [done ? `${done} set up` : '', stale ? `${stale} to update` : ''].filter(Boolean).join(' · ') || 'none set up yet', flush: true,
      trailing: ui.iconButton('refresh', 'Look again', load, { size: 'small' }), body: appGroups(clients, act) }));
  };
  const drawManual = () => {
    const able = clients.filter((c) => c.snippet);
    if (!able.length) { manual.replaceChildren(); return; }
    const c = able.find((x) => x.id === picked) || able[0];
    if (!c.transports.includes(transport)) transport = c.transports[0];
    const text = transport === 'http' ? c.httpSnippet : c.snippet;
    put(manual,
      h('div', { class: 'field-row' },
        ui.field('App', ui.select(able.map((x) => [x.id, x.name]), { value: c.id, onChange: (e) => { picked = e.target.value; drawManual(); } }), { grow: true }),
        c.transports.length > 1 ? ui.field('It reaches ApiMan', ui.seg([['stdio', 'By starting it'], ['http', 'Over HTTP']], transport, (v) => { transport = v; drawManual(); }, { label: 'How the app reaches ApiMan' })) : null),
      ui.hint(transport === 'http' ? 'Over HTTP the app talks to this running ApiMan, so ApiMan must be open. The entry holds the token below.'
        : 'The app starts its own ApiMan in the background when it needs it: ApiMan doesn\'t have to be open.'),
      c.path ? ui.field('Its file', ui.path(c.path)) : null,
      ui.field('Entry to add', h('pre', { class: 'code-block' }, text)),
      ui.actions(ui.button({ label: 'Copy entry', size: 'small', onClick: () => copy(text, 'Entry') }),
        c.command && transport === 'stdio' ? ui.button({ label: 'Copy command', variant: 'ghost', size: 'small', onClick: () => copy(c.command, 'Command') }) : null,
        c.id === 'claude-desktop' ? ui.button({ label: 'Download extension (.mcpb)', variant: 'ghost', size: 'small', onClick: () => { window.location.href = '/api/mcp/clients/claude-desktop/bundle'; } }) : null));
  };
  const drawHttp = () => {
    const url = ui.input({ code: true, value: info.http.url, readonly: true, spellcheck: 'false', 'aria-label': 'MCP address' });
    const tok = ui.input({ type: 'password', code: true, value: info.http.token, readonly: true, spellcheck: 'false', autocomplete: 'off', 'aria-label': 'MCP token' });
    let shown = false;
    const rotate = async () => {
      if (!(await ask({ title: 'Make a new token?', message: 'Every AI app connected over HTTP stops working until you set it up again. Apps that start ApiMan themselves are not affected.', ok: 'New token', danger: true }))) return;
      try { info = await api('POST', '/api/mcp/token/rotate', {}); toast('New token made. Set up the apps that use HTTP again.', 'ok'); load(); } catch (e) { toast(e.message, 'err'); }
    };
    httpBox.replaceChildren(
      ui.field('Address', ui.secretField(url, ui.iconButton('copy', 'Copy the address', () => copy(info.http.url, 'Address')))),
      ui.field('Token', ui.secretField(tok, ui.iconButton('eye', 'Show or hide the token', (e) => { shown = !shown; tok.type = shown ? 'text' : 'password'; e.currentTarget.replaceChildren(icon(shown ? 'eyeOff' : 'eye')); })),
        { hint: 'Sent as "Authorization: Bearer …". It lets an app on this computer use ApiMan: don\'t share it.' }),
      ui.actions(ui.button({ label: 'Copy token', size: 'small', onClick: () => copy(info.http.token, 'Token') }), ui.button({ label: 'New token', variant: 'ghost', size: 'small', onClick: rotate })));
  };
  async function load() {
    try {
      [info, { clients }] = await Promise.all([api('GET', '/api/mcp'), api('GET', '/api/mcp/clients')]);
      askBox.input.checked = info.askFirst;
      drawList(); drawManual(); drawHttp();
    } catch (e) { list.replaceChildren(ui.note(e.message, 'err')); }
  }
  load();
  return [
    ui.hint('Connect Claude, Cursor or another AI app, and it can do in ApiMan what you can: build and send requests, run collections, read results, commit and push. '
      + 'What it can\'t do is read a secret: tokens, passwords and keys reach it as ••• and it writes them as {{variables}}.'),
    list,
    ui.sectionHead('Your say', 'on what can\'t be undone', null),
    askBox,
    ui.hint('The AI app asks you too, in its own window. This is a second question that it can\'t answer for you.'),
    ui.sectionHead('Set up by hand', 'an app not listed, or its file somewhere else', null),
    manual,
    ui.sectionHead('Over HTTP', 'this computer only', null),
    httpBox,
  ];
}

// ---------------------------------------------------------------- the question before a destructive action
let watching = null, asking = false, told = null;

async function pollApprovals() {
  if (asking) return;
  let data;
  try { data = await api('GET', '/api/mcp/approvals'); } catch { return; }
  if (!data.askFirst) { watchApprovals(false); return; }
  const p = data.pending[0];
  if (!p) { told = null; return; }
  const open = document.querySelector('dialog[open]');
  if (open) { // never replace what the user is in the middle of
    if (told !== p.id) { told = p.id; toast(`An AI app is waiting for your answer (${p.title}): close this dialog to see it.`, 'warn'); }
    return;
  }
  asking = true;
  try {
    const lines = p.details.map((d) => `${d.name}: ${d.value}`).join('\n');
    const allow = await ask({ title: `Allow: ${p.title}?`, message: `An AI app connected to ApiMan wants to do this, and it can't be undone from there.${lines ? `\n\n${lines}` : ''}\n\nIt waits about ${Math.max(1, Math.round(p.secondsLeft / 60))} min for your answer.`,
      ok: 'Allow', cancel: 'Don\'t allow', danger: true, pre: true, background: true });
    const r = await api('POST', `/api/mcp/approvals/${p.id}`, { allow });
    if (!r.answered) toast('That question had already ended: the AI app stopped waiting.', 'muted');
    else toast(allow ? `Allowed: ${p.title}` : `Not allowed: ${p.title}`, allow ? 'ok' : 'muted');
  } catch (e) { toast(e.message, 'err'); } finally { asking = false; }
}

/** Looks for waiting questions while "ask me first" is on (every 2 s); with it off, only now and then, in case another window switched it on. */
export function watchApprovals(on) {
  clearInterval(watching);
  watching = setInterval(pollApprovals, on ? 2000 : 60000);
}

export async function initApprovals() {
  if (backend.mode !== 'local') return;
  try { watchApprovals((await api('GET', '/api/mcp/approvals')).askFirst); } catch { /* an older server: nothing to ask */ }
}

// ---------------------------------------------------------------- AI models (providers)
const TASK_LABELS = { default: 'Everything else', assistant: 'The assistant', explain: 'Explain a response', tests: 'Write tests', build: 'Build a request' };
const KEY_SOURCES = { store: 'kept in this computer\'s password store', env: 'from an environment variable' };

export function aiModelsPane() {
  const box = h('div');
  let data = null, states = [];

  const save = async (patch, said) => {
    try { data = await api('PUT', '/api/ai/settings', patch); if (said) toast(said, 'ok'); } catch (e) { toast(e.message, 'err'); }
    await load();
  };
  const setKey = async (p) => {
    const key = await ask({ title: `API key for ${p.name}`, message: `Kept in ${data.keyStore.name || 'this computer\'s password store'}, never in ApiMan's files, and never shown again.`, input: { label: 'API key', placeholder: 'Paste the key' }, ok: 'Save key' });
    if (!key) return;
    try { await api('POST', `/api/ai/providers/${p.id}/key`, { key }); toast(`Key saved for ${p.name}`, 'ok'); } catch (e) { toast(e.message, 'err'); }
    load();
  };
  const dropKey = async (p) => {
    if (!(await ask({ title: `Remove the key for ${p.name}?`, message: 'ApiMan forgets it. The key itself still works until you revoke it at the provider.', ok: 'Remove key', danger: true }))) return;
    try { await api('DELETE', `/api/ai/providers/${p.id}/key`); toast('Key removed', 'muted'); } catch (e) { toast(e.message, 'err'); }
    load();
  };
  const test = async (p, btn) => {
    btn.disabled = true;
    try {
      const r = await api('POST', `/api/ai/providers/${p.id}/test`, {});
      toast(r.ok ? `${p.name} answered with ${r.model} in ${(r.ms / 1000).toFixed(1)} s` : r.error.message, r.ok ? 'ok' : 'err');
    } catch (e) { toast(e.message, 'err'); }
    btn.disabled = false;
  };
  const remove = async (p) => {
    if (!(await ask({ title: `Remove ${p.name}?`, message: 'Its key is removed from this computer too.', ok: 'Remove', danger: true }))) return;
    const tasks = Object.fromEntries(Object.entries(data.settings.tasks).filter(([, t]) => t.provider !== p.id));
    save({ providers: data.settings.providers.filter((x) => x.id !== p.id), tasks }, `${p.name} removed`);
  };
  const add = () => {
    const kinds = Object.entries(data.kinds);
    const kindSel = ui.select(kinds.map(([k, v]) => [k, v.name]), { value: kinds[0][0], 'aria-label': 'Provider', onChange: () => drawForm() });
    const urlIn = ui.input({ code: true, spellcheck: 'false', autocomplete: 'off', 'aria-label': 'Base URL' });
    const urlField = ui.field('Base URL', urlIn);
    const form = h('div');
    const drawForm = () => {
      const k = data.kinds[kindSel.value];
      urlField.hidden = !(k.needsBaseUrl || k.defaultBaseUrl);
      urlIn.value = k.defaultBaseUrl || '';
      urlIn.placeholder = kindSel.value === 'azure' ? 'https://YOUR-RESOURCE.openai.azure.com' : 'https://host/v1';
    };
    const go = async () => {
      const kind = kindSel.value, k = data.kinds[kind];
      let id = kind, n = 1;
      while (data.settings.providers.some((p) => p.id === id)) id = `${kind}-${++n}`;
      const row = { id, kind, ...(n > 1 ? { name: `${k.name} ${n}` } : {}), ...(urlField.hidden ? {} : { baseUrl: urlIn.value.trim() }) };
      await save({ providers: [...data.settings.providers, row] }, `${k.name} added`);
      const made = states.find((p) => p.id === id);
      if (made && made.needsKey && !made.hasKey && data.keyStore.available) setKey(made);
    };
    form.append(h('div', { class: 'field-row' }, ui.field(null, kindSel, { grow: true }), ui.button({ label: 'Add provider', onClick: go })), urlField);
    drawForm();
    return form;
  };
  const row = (p) => {
    const kind = data.kinds[p.kind];
    const testBtn = ui.button({ label: 'Test', variant: 'ghost', size: 'small', 'aria-label': `Test ${p.name}`, onClick: (e) => test(p, e.currentTarget) });
    const modelIn = ui.input({ code: true, size: 'small', value: p.model || '', placeholder: 'model id', spellcheck: 'false', autocomplete: 'off', list: `models-${p.id}`, 'aria-label': `Model for ${p.name}` });
    const options = h('datalist', { id: `models-${p.id}` }, ...kind.suggest.map((m) => h('option', { value: m })));
    modelIn.addEventListener('focus', async () => { // the provider's own list, once, when it will answer
      if (options.dataset.live || !p.configured) return;
      options.dataset.live = '1';
      try { const r = await api('GET', `/api/ai/models?provider=${encodeURIComponent(p.id)}`); options.replaceChildren(...r.models.map((m) => h('option', { value: m.id }, m.name && m.name !== m.id ? m.name : null))); } catch { /* suggestions stay */ }
    });
    modelIn.addEventListener('change', () => save({ providers: data.settings.providers.map((x) => (x.id === p.id ? { ...x, model: modelIn.value.trim() } : x)) }, `${p.name} now uses ${modelIn.value.trim() || 'no model'}`));
    const state = p.local ? (p.reachable ? ['Answering', 'ok', 'On this computer: nothing leaves it.'] : ['Not running', 'warn', `Nothing answers at ${p.baseUrl || 'its address'}. Start it, then look again.`])
      : p.hasKey ? ['Ready', 'ok', `Key ${KEY_SOURCES[p.keySource] || 'set'}.`]
        : p.needsKey ? ['No key', 'warn', kind.env.length ? `Add a key, or set ${kind.env[0]} before starting ApiMan.` : 'Add a key.'] : ['Ready', 'ok', 'No key needed.'];
    return h('div', null,
      ui.panelRow({ tag: state[0], tone: state[1], title: p.name, text: state[2], action: testBtn }),
      h('div', { class: 'panel-row' }, ui.field('Model', h('div', null, modelIn, options), { grow: true }),
        p.local || !data.keyStore.available ? null : ui.button({ label: p.keySource === 'store' ? 'Replace key' : 'Add key', size: 'small', 'aria-label': `${p.keySource === 'store' ? 'Replace' : 'Add'} the key for ${p.name}`, onClick: () => setKey(p) }),
        p.keySource === 'store' ? ui.button({ label: 'Remove key', variant: 'ghost', size: 'small', 'aria-label': `Remove the key for ${p.name}`, onClick: () => dropKey(p) }) : null,
        ui.iconButton('trash', `Remove ${p.name}`, () => remove(p), { size: 'small' })));
  };
  const draw = () => {
    const s = data.settings;
    const taskRow = (task) => {
      const cur = s.tasks[task];
      const sel = ui.select([['', task === 'default' ? 'The first provider that is ready' : 'Same as everything else'], ...states.map((p) => [p.id, p.model ? `${p.name} · ${p.model}` : p.name])],
        { value: cur ? cur.provider : '', 'aria-label': `Model for: ${TASK_LABELS[task]}`, onChange: (e) => {
          const tasks = { ...s.tasks };
          if (e.target.value) tasks[task] = { provider: e.target.value }; else delete tasks[task];
          save({ tasks }, 'Saved');
        } });
      return ui.field(TASK_LABELS[task] || task, sel);
    };
    put(box,
      data.keyStore.available ? null : ui.note(`${data.keyStore.message} Until then a key can only come from an environment variable.`, 'warn'),
      ui.panel({ title: 'Providers', sub: states.length ? `${states.filter((p) => p.configured).length} ready` : '', flush: true,
        trailing: ui.iconButton('refresh', 'Look again', load, { size: 'small' }),
        body: states.length ? states.map(row) : ui.panelRow({ title: 'No provider yet', text: 'Add one below. Ollama and LM Studio run on this computer and need no key.' }) }),
      ui.sectionHead('Add a provider', null, null),
      add(),
      states.length ? ui.sectionHead('Which one does what', 'a small model is enough for small jobs', null) : null,
      states.length ? h('div', { class: 'grid-2' }, ...data.tasks.map(taskRow)) : null,
      ui.sectionHead('What may be sent', 'each can be switched off', null),
      ...Object.entries(data.features).map(([f, text]) => ui.check({ label: TASK_LABELS[f] || f, help: text.replace(/^[^:]*:\s*/, 'Sends '), checked: s.features[f] !== false,
        onChange: (e) => save({ features: { ...s.features, [f]: e.target.checked } }, 'Saved') })),
      ui.check({ label: 'Hide secrets before anything is sent', help: 'Tokens, passwords and keys are replaced by ••• in what a model sees. Leave this on.', checked: s.maskSecrets !== false,
        onChange: async (e) => {
          const on = e.target.checked;
          if (!on && !(await ask({ title: 'Send secrets to the model?', message: 'With this off, tokens, passwords and keys in your requests and responses go to the provider as they are.', ok: 'Send them', danger: true }))) { e.target.checked = true; return; }
          save({ maskSecrets: on }, on ? 'Secrets are hidden again' : 'Secrets are no longer hidden');
        } }));
  };
  async function load() {
    try {
      [data, { providers: states }] = await Promise.all([api('GET', '/api/ai/settings'), api('GET', '/api/ai/providers')]);
      draw();
    } catch (e) { box.replaceChildren(ui.note(e.message, 'err')); }
  }
  load();
  return [
    ui.hint('The models ApiMan itself may call. Nothing is sent to one until you ask for it, and a provider on this computer (Ollama, LM Studio) sends nothing anywhere. '
      + 'Connecting Claude or Cursor to ApiMan is a different thing and needs none of this: see AI apps.'),
    box,
  ];
}

/** The AI dialog: 'apps' (connect an AI app) or 'models' (the providers ApiMan may call). */
export function openAi(tab = 'apps') {
  const parts = dlgTabs([{ key: 'apps', label: 'Apps', content: aiAppsPane() }, { key: 'models', label: 'Models', content: aiModelsPane() }]); // the dialog is titled AI: its tabs need not say it again
  openDialog({ title: 'AI', wide: true, tall: true, cancel: 'Close', body: parts, onOpen: () => { if (tab === 'models') parts[0].lastElementChild.click(); } });
}
