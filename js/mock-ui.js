// Mock servers (backend/mock.py): a collection's saved examples served on a local port. Local mode only.
import { h } from './dom.js';
import { toast, ui } from './ui.js';
import { backend, state } from './state.js';
import { api } from './storage.js';
import { openDialog } from './dialog.js';

export const mocksAvailable = () => backend.mode === 'local';
/** Running mocks by collection id, refreshed by refreshMocks(): the collection menu shows whether one runs. */
export const mockState = new Map();
export async function refreshMocks() {
  if (!mocksAvailable()) return mockState;
  const list = await api('GET', '/api/mocks').catch(() => []);
  mockState.clear();
  for (const m of list) mockState.set(m.id, m);
  return mockState;
}

const when = (t) => new Date(t * 1000).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' });

/** The Mock server dialog of a collection: start it (port, delay), or see its address, what it answers and its hits. */
export async function openMock(cid) {
  await refreshMocks();
  const name = (state.colList.find((c) => c.id === cid) || {}).name || cid;
  const running = mockState.has(cid) ? await api('POST', '/api/mocks/one', { id: cid }).catch(() => null) : null;
  let timer = null;
  const portIn = ui.input({ type: 'number', num: true, min: '1024', max: '65535', placeholder: 'Any free port', value: running ? String(running.port) : '', 'aria-label': 'Port' });
  const delayIn = ui.input({ type: 'number', num: true, min: '0', max: '10000', step: '50', value: String(running ? running.delay : 0), 'aria-label': 'Delay in milliseconds' });
  const settings = h('div', { class: 'grid-2' }, ui.field('Port', portIn, { hint: 'Empty: a free port is chosen.' }), ui.field('Delay (ms)', delayIn, { hint: 'Every answer waits this long: try your loading states.' }));
  const start = async () => {
    try {
      await api('POST', '/api/mocks/start', { id: cid, port: Number(portIn.value) || 0, delay: Number(delayIn.value) || 0 });
    } catch (e) { toast(e.message, 'err'); return false; }
    await refreshMocks();
    toast(running ? 'Mock server restarted' : 'Mock server started', 'ok');
    openMock(cid);
    return true;
  };
  if (!running) {
    openDialog({
      title: `Mock server: ${name}`,
      body: [
        ui.hint('Serves this collection\'s saved examples on a port of this computer, so a front end or a test can call the API before it exists. Requests are matched by method and path; {{variables}} and :params match any segment.'),
        settings,
        ui.hint('No examples yet? Send a request and choose Save example on its response. An imported OpenAPI spec already has them.'),
      ],
      buttons: [{ label: 'Start mock server', primary: true, onClick: () => { start(); return true; } }],
    });
    return;
  }
  const routesTable = h('table', { class: 'grid boxed' }, h('thead', null, h('tr', null, h('th', null, 'Request'), h('th', null, 'Examples'))),
    h('tbody', null, ...(running.routes || []).map((r) => h('tr', null,
      h('td', { class: 'mono clip', title: `${r.name}: ${r.method} ${r.path}` }, ui.method(r.method), ' ', r.path),
      h('td', { class: 'tight' }, r.examples.length ? r.examples.map((e) => (e.name.startsWith(String(e.code)) ? e.name : `${e.code} ${e.name}`)).join(', ') : ui.hint('No examples: answers 501'))))));
  const logBody = h('tbody');
  const drawLog = (log) => logBody.replaceChildren(...(log.length ? log.slice(0, 30).map((x) => h('tr', null,
    h('td', { class: 'tight' }, when(x.at)), h('td', { class: 'mono clip', title: x.path }, ui.method(x.method), ' ', x.path),
    h('td', { class: 'num' }, ui.status(x.status, { small: true })), h('td', { class: 'tight wide' }, x.example || '–'))) : [h('tr', null, h('td', { colspan: '4' }, ui.hint('No requests yet.')))]));
  drawLog(running.log || []);
  const poll = async () => {
    timer = null;
    const one = await api('POST', '/api/mocks/one', { id: cid }).catch(() => null);
    if (!one || !logBody.isConnected) return;
    drawLog(one.log || []);
    timer = setTimeout(poll, 2000);
  };
  timer = setTimeout(poll, 2000);
  const copy = () => navigator.clipboard.writeText(running.url).then(() => toast('Copied', 'ok'), () => toast('Copying was blocked by the browser.', 'err'));
  openDialog({
    title: `Mock server: ${name}`, wide: true, focus: '#dlgFoot .btn.primary',
    body: [
      ui.toolbar([ui.dot({ tone: 'ok', label: 'Running' }), h('code', { class: 'inline' }, running.url)], [ui.button({ label: 'Copy address', variant: 'ghost', size: 'small', onClick: copy, 'data-pure': '' })]),
      ui.hint(`Use it as your base URL: ${running.url}/… Pick an example with the x-mock-response-name or x-mock-response-code header. Saved changes are served at once.`),
      ui.sectionHead('What it answers', `${(running.routes || []).length} saved requests`, null), routesTable,
      ui.sectionHead('Settings', 'Restart to use a new port or delay', null), settings,
      ui.sectionHead('Requests', 'newest first, every 2 seconds', null),
      h('table', { class: 'grid boxed' }, h('thead', null, h('tr', null, h('th', { class: 'tight' }, 'Time'), h('th', null, 'Request'), h('th', { class: 'num' }, 'Status'), h('th', { class: 'tight wide' }, 'Example'))), logBody),
    ],
    cancel: false,
    onClose: () => { if (timer) clearTimeout(timer); },
    buttons: [
      { label: 'Stop', danger: true, solid: true, left: true, onClick: async () => { await api('POST', '/api/mocks/stop', { id: cid }).catch((e) => toast(e.message, 'err')); await refreshMocks(); toast('Mock server stopped', 'muted'); return true; } },
      { label: 'Restart with these settings', onClick: () => { start(); return true; } },
      { label: 'Done', primary: true, onClick: () => true },
    ],
  });
}
