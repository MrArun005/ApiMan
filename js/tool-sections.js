// The rail's Mock servers and Docs sections (as designed): every collection, with its mock server or its docs one
// click away. Both build on the dialogs in mock-ui.js and docs-ui.js. Local mode only.
import { h } from './dom.js';
import { toast, ui } from './ui.js';
import { state } from './state.js';
import { api } from './storage.js';
import { countRequests } from './model.js';
import { withCol } from './sidebar.js';
import { mockState, openMock, refreshMocks } from './mock-ui.js';
import { openDocs } from './docs-ui.js';
import { plural } from './folder.js';

const wrap = (...kids) => h('div', { class: 'automation' }, ...kids);
const examplesOf = (col) => { let n = 0; const walk = (items) => (items || []).forEach((it) => { if (Array.isArray(it.item)) walk(it.item); else n += (it.response || []).length; }); walk(col.item); return n; };

export async function renderMocks(view) {
  await refreshMocks();
  const cols = await Promise.all(state.colList.map((c) => withCol(c.id).then((col) => ({ c, col })).catch(() => ({ c, col: null }))));
  const running = cols.filter(({ c }) => mockState.has(c.id)).length;
  const again = () => renderMocks(view).catch((e) => toast(e.message, 'err'));
  const rows = cols.map(({ c, col }) => {
    const m = mockState.get(c.id);
    const ex = col ? examplesOf(col) : 0;
    return h('tr', null,
      h('td', null, c.name, h('div', { class: 'hint' }, col ? `${plural(countRequests(col.item), 'request')} · ${plural(ex, 'saved example')}` : 'Can\'t be read')),
      h('td', { class: 'tight' }, m ? ui.pill('Running', 'ok') : ui.pill('Stopped', 'muted')),
      h('td', { class: 'mono clip' }, m ? m.url : ''),
      h('td', { class: 'num wide' }, m ? plural(m.hits, 'request') : ''),
      h('td', { class: 'tight' },
        m ? ui.button({ label: 'Stop', variant: 'ghost', size: 'small', onClick: async () => { await api('POST', '/api/mocks/stop', { id: c.id }).catch((e) => toast(e.message, 'err')); again(); } })
          : ui.button({ label: 'Start', size: 'small', onClick: async () => { try { await api('POST', '/api/mocks/start', { id: c.id }); toast(`Mock server of ${c.name} started`, 'ok'); } catch (e) { toast(e.message, 'err'); } again(); } }),
        ' ', ui.button({ label: 'Details…', variant: 'ghost', size: 'small', onClick: () => openMock(c.id).catch((e) => toast(e.message, 'err')) })));
  });
  view.replaceChildren(wrap(
    ui.pageHead({ title: 'Mock servers', sub: `${running} running · each serves a collection's saved examples on a port of this computer`,
      actions: [ui.iconButton('refresh', 'Refresh', again)] }),
    state.colList.length ? ui.panel({ title: 'Collections', sub: 'save a response as an example (Save example) to give a request an answer', flush: true,
      body: h('table', { class: 'grid' }, h('thead', null, h('tr', null, h('th', null, 'Collection'), h('th', { class: 'tight' }, 'State'), h('th', null, 'Address'), h('th', { class: 'num wide' }, 'Served'), h('th', { class: 'tight' }, ''))), h('tbody', null, ...rows)) })
      : ui.emptyPane({ icon: 'folder', title: 'No collections yet', text: 'Import or create a collection: its saved examples become a mock server.' })));
}

export async function renderDocs(view) {
  const cols = await Promise.all(state.colList.map((c) => withCol(c.id).then((col) => ({ c, col })).catch(() => ({ c, col: null }))));
  const rows = cols.map(({ c, col }) => h('tr', null,
    h('td', null, c.name, col ? null : h('div', { class: 'hint' }, 'Can\'t be read')),
    h('td', { class: 'num' }, col ? String(countRequests(col.item)) : ''),
    h('td', { class: 'num' }, col ? String(examplesOf(col)) : ''),
    h('td', { class: 'tight' }, col ? ui.button({ label: 'Open docs…', size: 'small', onClick: () => openDocs(c.id).catch((e) => toast(e.message, 'err')) }) : null)));
  view.replaceChildren(wrap(
    ui.pageHead({ title: 'Docs', sub: 'One HTML page per collection: every request, its parameters, a cURL line and saved examples, with secrets left out' }),
    state.colList.length ? ui.panel({ title: 'Collections', sub: 'save a page to docs/ in the data folder and publish it with GitHub Pages', flush: true,
      body: h('table', { class: 'grid' }, h('thead', null, h('tr', null, h('th', null, 'Collection'), h('th', { class: 'num' }, 'Requests'), h('th', { class: 'num' }, 'Saved examples'), h('th', { class: 'tight' }))), h('tbody', null, ...rows)) })
      : ui.emptyPane({ icon: 'folder', title: 'No collections yet', text: 'Import or create a collection to document it.' })));
}
