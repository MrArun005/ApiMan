// The rail's Mock servers and Docs sections (as designed): every collection, with its mock server or its docs one
// click away. Both build on the dialogs in mock-ui.js and docs-ui.js. Local mode only.
import { download, h } from './dom.js';
import { toast, ui } from './ui.js';
import { state } from './state.js';
import { api } from './storage.js';
import { countRequests } from './model.js';
import { withCol } from './sidebar.js';
import { mockState, openMock, refreshMocks } from './mock-ui.js';
import { collectionDocsHtml } from './docs-gen.js';
import { plural } from './folder.js';

const put = (el, ...kids) => { el.append(...kids); return el; };
const wrap = (...kids) => h('div', { class: 'automation' }, ...kids);
const examplesOf = (col) => { let n = 0; const walk = (items) => (items || []).forEach((it) => { if (Array.isArray(it.item)) walk(it.item); else n += (it.response || []).length; }); walk(col.item); return n; };

/** Every request of a collection, with its folder path and how many saved examples it has (what a mock server can answer with). */
const coverage = (col) => { const out = []; const walk = (items, path) => (items || []).forEach((it) => { if (Array.isArray(it.item)) walk(it.item, [...path, it.name]); else out.push({ id: it.id, name: it.name, method: (it.request && it.request.method) || 'GET', examples: (it.response || []).length }); }); walk(col.item, []); return out; };
const clock = (t) => new Date(t * 1000).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' });
let mockPick = null;   // the collection whose mock server is shown
let mockTimer = null;  // its request log is read again every 2 seconds while the page shows it

/** Mock servers: the collections on the left, the picked one's server on the right (address, what it answers, the requests it served). */
export async function renderMocks(view) {
  clearTimeout(mockTimer);
  await refreshMocks();
  const cols = await Promise.all(state.colList.map((c) => withCol(c.id).then((col) => ({ c, col })).catch(() => ({ c, col: null }))));
  const again = () => renderMocks(view).catch((e) => toast(e.message, 'err'));
  if (!cols.length) {
    view.replaceChildren(wrap(ui.pageHead({ title: 'Mock servers', sub: 'A collection\'s saved examples, answered on this computer before the real API exists' }),
      ui.emptyPane({ icon: 'server', title: 'No collections yet', text: 'Import or create a collection: its saved examples become a mock server.' })));
    return;
  }
  // shown first: one that is running, else one that could start, else the first
  if (!cols.some(({ c }) => c.id === mockPick)) mockPick = (cols.find(({ c }) => mockState.has(c.id)) || cols.find((x) => x.col && coverage(x.col).some((r) => r.examples)) || cols[0]).c.id;
  const { c, col } = cols.find((x) => x.c.id === mockPick);
  const running = mockState.has(c.id) ? await api('POST', '/api/mocks/one', { id: c.id }).catch(() => null) : null;
  const reqs = col ? coverage(col) : [];
  const withEx = reqs.filter((r) => r.examples).length;
  const runningCount = cols.filter((x) => mockState.has(x.c.id)).length;

  const list = ui.panel({ title: 'Collections', sub: `${runningCount} of ${cols.length} running`, flush: true, body: cols.map((x) => {
    const n = x.col ? coverage(x.col) : [], ex = n.filter((r) => r.examples).length;
    return ui.panelRow({ title: x.c.name, text: !x.col ? 'Can\'t be read' : ex ? `${ex} of ${n.length} requests have an example` : 'Needs a saved example to start',
      ...(mockState.has(x.c.id) ? { tag: 'Running', tone: 'ok', tagEnd: true } : { note: 'Stopped' }), on: x.c.id === mockPick, onClick: () => { mockPick = x.c.id; again(); } });
  }) });
  const answers = ui.panel({ title: `What ${c.name} can answer`, sub: `${withEx} of ${reqs.length}`, flush: true,
    body: reqs.length ? reqs.map((r) => ui.panelRow({ lead: ui.method(r.method), title: r.name, ...(r.examples ? { note: plural(r.examples, 'example') } : { tag: 'No example', tone: 'warn', tagEnd: true }) }))
      : ui.panelRow({ title: 'No requests', text: 'This collection is empty.' }),
    foot: 'To add one: send the request and choose Save example on its response.' });

  const start = async (opts = {}) => { try { await api('POST', '/api/mocks/start', { id: c.id, ...opts }); toast(`Mock server of ${c.name} started`, 'ok'); } catch (e) { toast(e.message, 'err'); } again(); };
  const stop = async () => { await api('POST', '/api/mocks/stop', { id: c.id }).catch((e) => toast(e.message, 'err')); toast(`Mock server of ${c.name} stopped`, 'muted'); again(); };
  const options = ui.button({ label: 'Options…', variant: 'ghost', size: 'small', onClick: () => openMock(c.id).then(again, (e) => toast(e.message, 'err')) });
  let detail;
  if (running) {
    const copy = () => navigator.clipboard.writeText(running.url).then(() => toast('Address copied', 'ok'), () => toast('Copying was blocked by the browser.', 'err'));
    const logBody = h('tbody'), served = ui.value(String(running.hits ?? (running.log || []).length));
    const drawLog = (log) => logBody.replaceChildren(...(log.length ? log.slice(0, 40).map((x) => h('tr', null,
      h('td', { class: 'tight' }, clock(x.at)), h('td', { class: 'tight' }, ui.method(x.method)), h('td', { class: 'mono clip', title: x.path }, x.path),
      h('td', { class: 'tight wide' }, x.example || ui.hint('No saved example')), h('td', { class: 'num' }, ui.status(x.status, { small: true })))) : [h('tr', null, h('td', { colspan: '5' }, ui.hint('No requests yet. Point your app at the address above.')))]));
    drawLog(running.log || []);
    const poll = async () => {
      const one = await api('POST', '/api/mocks/one', { id: c.id }).catch(() => null);
      if (!one || !logBody.isConnected) return;
      drawLog(one.log || []); if (one.hits != null) served.textContent = String(one.hits);
      mockTimer = setTimeout(poll, 2000);
    };
    mockTimer = setTimeout(poll, 2000);
    detail = ui.panel({ title: c.name, badge: ui.pill('Running', 'ok'), flush: true,
      trailing: [h('code', { class: 'inline' }, running.url), ui.button({ label: 'Copy', variant: 'ghost', size: 'small', onClick: copy }), options, ui.button({ label: 'Stop', size: 'small', onClick: stop })],
      body: [
        ui.meta([h('span', null, 'Served ', served), h('span', null, 'Answers ', ui.value(`${withEx} of ${reqs.length} requests`)), running.delay ? h('span', null, 'Delay ', ui.value(`${running.delay} ms`)) : null].filter(Boolean)),
        h('table', { class: 'grid' }, h('thead', null, h('tr', null, h('th', { class: 'tight' }, 'Time'), h('th', { class: 'tight' }, 'Method'), h('th', null, 'Path'), h('th', { class: 'tight wide' }, 'Answered with'), h('th', { class: 'num' }, 'Status'))), logBody)],
      foot: 'Newest first. Use the address as the base URL of your app.' });
  } else {
    detail = ui.panel({ title: c.name, sub: 'Stopped', flush: true, trailing: [options, ui.button({ label: 'Start', size: 'small', disabled: !withEx || null, title: withEx ? null : 'Needs a saved example first', onClick: () => start() })],
      body: ui.emptyPane({ icon: 'server', title: withEx ? `${c.name} is ready to start` : 'Nothing to answer with yet',
        text: withEx ? `It will answer ${plural(withEx, 'request')} with their saved examples, on a port of this computer.` : 'Open a request, send it, and choose Save example on its response. The mock server then has an answer for it.',
        actions: withEx ? [ui.button({ label: 'Start mock server', onClick: () => start() })] : [] }),
      foot: 'Options sets the port and a delay for every answer.' });
  }
  view.replaceChildren(wrap(
    ui.pageHead({ title: 'Mock servers', sub: 'A collection\'s saved examples, answered on this computer before the real API exists' }),
    ui.panelsSplit([list, answers], detail)));
}

let docsPick = null; // the collection whose page is shown
const docsDesc = (it) => { const d = (it.request && it.request.description) ?? it.description; return !!(typeof d === 'string' ? d : d && d.content); };
/** Every request of a collection, for the docs: whether it says what it does and whether it has a saved example. */
const docsCover = (col) => { const out = []; const walk = (items) => (items || []).forEach((it) => { if (Array.isArray(it.item)) walk(it.item); else out.push({ described: docsDesc(it), examples: (it.response || []).length }); }); walk(col.item); return out; };
const fingerprint = async (html) => { // the same as backend/docs.py: the page without its footer's date
  const bytes = new TextEncoder().encode(html.replace(/Made with ApiMan on .*?\. Secret-looking/, 'Made with ApiMan. Secret-looking'));
  return [...new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))].map((b) => b.toString(16).padStart(2, '0')).join('');
};
const savedWhen = (t) => { const d = new Date(t * 1000), today = d.toDateString() === new Date().toDateString(); return `${today ? 'today' : d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' })} at ${d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })}`; };

/** Docs: the collections on the left with whether their page is saved, the picked one's page on the right, exactly as it would be saved. */
export async function renderDocs(view) {
  const head = ui.pageHead({ title: 'Docs', sub: 'One HTML page per collection, with secrets left out. Saved pages go to docs in the data folder, ready for GitHub Pages' });
  const cols = await Promise.all(state.colList.map((c) => withCol(c.id).then((col) => ({ c, col })).catch(() => ({ c, col: null }))));
  if (!cols.length) { view.replaceChildren(wrap(head, ui.emptyPane({ icon: 'folder', title: 'No collections yet', text: 'Import or create a collection to document it.' }))); return; }
  const again = () => renderDocs(view).catch((e) => toast(e.message, 'err'));
  const nameOf = (x) => (x.col && x.col.info && x.col.info.name) || x.c.name;
  const status = await api('POST', '/api/docs/status', { names: cols.map(nameOf) }).catch(() => ({}));
  // saved: the page in docs/; fresh: it says what the collection says now
  for (const x of cols) {
    x.saved = status[nameOf(x)] || null;
    x.html = x.col ? collectionDocsHtml(x.col, { generated: new Date().toLocaleDateString() }) : '';
    x.fresh = x.saved && x.html && crypto.subtle ? (await fingerprint(x.html).catch(() => null)) === x.saved.hash : !!x.saved;
  }
  if (!cols.some((x) => x.c.id === docsPick)) docsPick = cols[0].c.id;
  const cur = cols.find((x) => x.c.id === docsPick), name = nameOf(cur);
  const savedCount = cols.filter((x) => x.saved).length;

  const list = ui.panel({ title: 'Collections', sub: `${savedCount} of ${cols.length} saved`, flush: true, body: cols.map((x) => {
    const n = x.col ? countRequests(x.col.item) : 0, ex = x.col ? examplesOf(x.col) : 0;
    return ui.panelRow({ title: x.c.name, text: x.col ? `${plural(n, 'request')}, ${ex ? plural(ex, 'example') : 'no examples'}` : 'Can\'t be read',
      ...(!x.saved ? { note: 'Not saved' } : x.fresh ? { note: 'Saved' } : { tag: 'Changed', tone: 'warn', tagEnd: true }), on: x.c.id === docsPick, onClick: () => { docsPick = x.c.id; again(); } });
  }) });
  if (!cur.col) { view.replaceChildren(wrap(head, ui.panelsSplit([list], ui.panel({ title: cur.c.name, flush: true, body: ui.emptyPane({ icon: 'alert', title: 'This collection can\'t be read', text: 'Open it in Requests to see what is wrong with its file.' }) })))); return; }

  const cover = docsCover(cur.col), noDesc = cover.filter((r) => !r.described).length, noEx = cover.filter((r) => !r.examples).length;
  const publish = ui.panel({ title: `Publish ${name}`, body: put(ui.timeline(),
    ui.tlStep({ mark: cur.saved ? 'ok' : 'todo', text: cur.saved ? 'Saved' : 'Save the page', sub: cur.saved ? `${cur.saved.path}, ${savedWhen(cur.saved.saved)}` : 'Save page writes it to docs in the data folder.' }),
    ui.tlStep({ mark: 'todo', text: 'Commit the docs folder and push', sub: 'In Changes, like any other file of the folder.' }),
    ui.tlStep({ mark: 'todo', text: 'Switch on GitHub Pages for the docs folder', sub: 'Once, in the repository\'s settings. The page then updates with every push.' })),
  trailing: ui.button({ label: 'Go to Changes', variant: 'ghost', size: 'small', onClick: () => document.dispatchEvent(new CustomEvent('apiman:section', { detail: 'changes' })) }) });
  const worth = noDesc || noEx ? ui.panel({ title: 'Worth adding first', flush: true, body: [
    noDesc ? ui.panelRow({ title: 'Requests without a description', note: `${noDesc} of ${cover.length}` }) : null,
    noEx ? ui.panelRow({ title: 'Requests without a saved example', note: `${noEx} of ${cover.length}` }) : null] }) : null;

  const file = `${name.replace(/[^\w.-]+/g, '-').replace(/^-+|-+$/g, '') || 'api'}-docs.html`;
  const save = async () => { try { const r = await api('POST', '/api/docs/save', { name, html: cur.html }); toast(`Saved ${r.path}: commit it in Changes`, 'ok'); } catch (e) { toast(e.message, 'err'); } again(); };
  // the preview runs nothing: a sandboxed frame with no scripts, and the page's own policy allows only its inline styles
  const frame = h('iframe', { class: 'preview themed', title: `Docs of ${name}`, sandbox: '', srcdoc: cur.html });
  const detail = ui.panel({ title: name, badge: cur.saved && !cur.fresh ? ui.pill('Changed since saved', 'warn') : null,
    sub: !cur.saved ? 'Not saved yet' : cur.fresh ? 'Saved, and up to date with the collection' : '', flush: true,
    trailing: [ui.button({ label: 'Download', variant: 'ghost', size: 'small', onClick: () => { download(file, cur.html, 'text/html'); toast('Docs downloaded', 'ok'); } }),
      ui.button({ label: cur.saved ? 'Save again' : 'Save page', size: 'small', disabled: (cur.saved && cur.fresh) || null, title: cur.saved && cur.fresh ? 'The saved page is up to date' : null, onClick: save })],
    body: frame, foot: 'The page exactly as it is saved. Tokens, passwords, API keys and cookies are never written to it.' });
  view.replaceChildren(wrap(head, ui.panelsSplit([list, publish, worth], detail)));
}
