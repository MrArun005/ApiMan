// Automation: Robot Framework projects, runs, dashboard (its own window, #automation).
import { $, $$, download, h } from './dom.js';
import { fmtMs, fmtSize } from './util.js';
import { toast, ui } from './ui.js';
import { automationWin, backend, ls, state } from './state.js';
import { API_TOKEN, api } from './storage.js';
import { plural } from './folder.js';
import { countRequests } from './model.js';
import { mutateDoc, refreshEnvironments } from './data.js';
import { withCol } from './sidebar.js';
import { fitTabs, showMenu } from './menus.js';
import { codeEditor } from './editor.js';
import { openDialog } from './dialog.js';
import { editEnvironment, renderEnvPicker } from './doc-dialogs.js';
import { runCollection } from './runner.js';
import { MAX_CASES, MAX_ROWS_PER_REQUEST, caseVerdict, datasetsFrom, headerObj, normKey } from './suites.js';
import { collectionHosts, collectionVars, pairFor, planSuite } from './suite-plan.js';
import { FORMATS, compareReportDef, compareRows, exportReport, runReportDef } from './run-reports.js';
import { openBuilder, reportTemplates } from './report-builder.js';

// aborts the collection run going in this page; outlives one Automation view (Edit environment reopens it), so Stop still reaches it
let suiteCtrl = null;

// =====================================================================================================
// Automation: Robot Framework projects (UI with the Browser library, API with RequestsLibrary), run live
// =====================================================================================================
/** A run file (screenshot, log.html) as a blob URL or text: /api needs the session token, so <img src> can't fetch it. */
async function runFile(runId, name, as = 'url') {
  const r = await fetch(`/api/robot/runs/${encodeURIComponent(runId)}/files/${name.split('/').map(encodeURIComponent).join('/')}`, { headers: API_TOKEN ? { 'X-ApiMan-Token': API_TOKEN } : {} });
  if (!r.ok) throw new Error(`Couldn't open ${name} (${r.status}).`);
  return as === 'text' ? r.text() : URL.createObjectURL(await r.blob());
}

/** A row's result: a dot and a word, and a success in plain grey (colour is for what failed, needs attention or is live). */
const rowState = (text, tone) => ui.state(text, tone === 'ok' ? 'muted' : tone);
const TRIGGER_NAMES = { manual: 'Manual', all: 'Run all', ci: 'CI' };
let runTrigger = 'manual'; // what starts the next run: a Run button, or Run all projects
const runTone = (st) => ({ PASS: 'ok', passed: 'ok', FAIL: 'err', failed: 'err', SKIP: 'muted', stopped: 'warn', running: '' }[st] || 'muted');
export const fmtWhen = (t) => new Date(t * 1000).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
/** Two run times side by side: to the second when they fall in the same minute (else they'd read the same). */
const whenPair = (a, b) => {
  if (fmtWhen(a) !== fmtWhen(b)) return `${fmtWhen(a)} vs ${fmtWhen(b)}`;
  const sec = (t) => new Date(t * 1000).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  return `${sec(a)} vs ${sec(b)}`;
};

/** The http(s) URLs among an environment's enabled values: what its app answers at. */
const envUrls = (doc) => ((doc && doc.values) || []).filter((v) => v.enabled !== false && v.type !== 'secret' && /^https?:\/\/\S+$/i.test(String(v.value || '').trim()))
  .map((v) => ({ key: v.key, url: String(v.value).trim() }));
/** An app's address for comparing: scheme, host, port; localhost and 127.0.0.1 are the same. */
export const appKey = (u) => { try { const x = new URL(u); const host = ['127.0.0.1', '[::1]'].includes(x.hostname) ? 'localhost' : x.hostname; return `${x.protocol}//${host}:${x.port || (x.protocol === 'https:' ? 443 : 80)}`; } catch { return u; } };

/** Automation lives in its own window (#automation): open it, or bring it forward when it's already open
 *  (never reloaded: a collection run going there runs in that page). */
export function showAutomation() {
  if (automationWin.only) return; // this is that window
  if ($('#automationView')) { document.dispatchEvent(new CustomEvent('apiman:section', { detail: 'automation' })); return; } // a section now
  const shell = window.pywebview && window.pywebview.api; // the desktop app: a native window, not a pop-up
  if (shell && shell.open_window) { shell.open_window(`${location.pathname}${location.search}#automation`, 'Automation · ApiMan'); return; }
  const win = window.open('', 'apiman-automation');
  if (win) {
    try { if (win.location.href === 'about:blank') win.location.href = `${location.pathname}${location.search}#automation`; } catch { /* not ours to read */ }
    win.focus();
    return;
  }
  toast('Pop-ups are blocked, so Automation opens here: allow them to give it its own window.', 'warn');
  openAutomation().catch((err) => toast(err.message, 'err'));
}
/** A test's identity across runs: its file and name (newer runs), else suite and name. */
const testKey = (t) => t.key || `${t.suite} › ${t.name}`;
const MAX_HTTP_ROWS = 3000; // API calls a run view keeps in memory
/** Automation as a section of the main window (the rail's Automation), as designed; built once and kept, so a run
 *  going on keeps going while you look at requests. The old own-window page (#automation) still opens it as a dialog. */
let mounted = null;
export async function mountAutomation(el) {
  if (mounted && mounted.el === el) return mounted.loading.then(() => mounted.refresh()); // a second click while it builds waits for it
  mounted = { el, refresh: () => Promise.resolve() };
  mounted.loading = openAutomation(el).catch((e) => { mounted = null; throw e; });
  await mounted.loading;
}
export async function openAutomation(mountEl = null) {
  const alive = () => (mountEl ? mountEl.isConnected : $('#dlg').open);
  let projects = await api('GET', '/api/robot/projects');
  const saved = ls.get('apiman:automation', {});
  const remember = (k, v) => { saved[k] = v; ls.set('apiman:automation', saved); };
  const rememberTags = () => { if (project) remember('includes', { ...(saved.includes || {}), [project.id]: tagsIn.value }); };
  let project = null;      // the open project's details
  let run = null;          // { id, offset, timer, meta } of the run shown
  let shotUrl = null;      // blob URL of the screenshot shown
  let http = [];           // HTTP calls of the run shown
  let dataText = saved.data || '{\n  \n}';

  // ---- controls ----
  saved.envs = saved.envs || {}; // project id -> environment chosen for it
  /** Until one is chosen for a project: the environment that has most of the keys it needs (Robot ignores case, spaces, _). */
  const bestEnv = (keys, { fallback = true, hosts = null } = {}) => {
    // hosts: where the project's APIs live (its paired collection's own URLs): an environment pointing there wins,
    // so the Robot tests and the collection share one environment; keys only break ties
    const norm = (k) => String(k).replace(/[\s_]/g, '').toLowerCase();
    const want = new Set(keys.map(norm));
    const score = (e) => {
      const doc = state.envs[e.id] || {};
      const sameHost = hosts && hosts.size && envUrls(doc).some((u) => hosts.has(appKey(u.url))) ? 100 : 0;
      return sameHost + (doc.values || []).filter((v) => want.has(norm(v.key))).length;
    };
    const best = state.envList.map((e) => [e.id, score(e)]).sort((a, b) => b[1] - a[1])[0];
    if (best && best[1]) return best[0];
    if (!fallback) return null;
    const known = (id) => id && state.envList.some((e) => e.id === id);
    return known(saved.env) ? saved.env : known(state.activeEnv) ? state.activeEnv : null; // what was chosen before
  };
  const projSel = ui.select(projects.map((p) => [p.id, p.name]), { value: projects.some((p) => p.id === saved.project) ? saved.project : (projects[0] || {}).id,
    onChange: () => { remember('project', projSel.value); loadProject().catch((e) => toast(e.message, 'err')); } });
  const targetSel = ui.select([['', 'Everything']], { 'aria-label': 'What to run', onChange: () => remember('target', targetSel.value) });
  const envSel = ui.select([], { 'aria-label': 'Environment', onChange: () => { saved.envs[projSel.value] = envSel.value; remember('envs', saved.envs); renderKeys(); renderSuite(); drawEnvDot(); } });
  const drawEnvDot = () => { envDot.className = `dot ${envSel.value ? 'ok' : 'muted'}`; };
  // ApiMan environments, then the project's own variable files (env/qa.yaml, config/prod.py) as "file:<path>"
  const fillEnvs = () => {
    const keep = (project && saved.envs[project.id]) ?? envSel.value ?? '';
    const files = project ? project.varfiles : [];
    envSel.replaceChildren(...ui.select([['', 'No environment'],
      ...(state.envList.length ? [{ group: 'ApiMan environments', options: state.envList.map((e) => [e.id, e.name]) }] : []),
      ...(files.length ? [{ group: 'Project variable files', options: files.map((f) => [`file:${f}`, f]) }] : [])], { value: keep }).childNodes);
    envSel.value = [...envSel.options].some((o) => o.value === keep) ? keep : '';
  };
  fillEnvs();
  const tagsIn = ui.input({ placeholder: 'any', 'aria-label': 'Only tests tagged (comma-separated; empty: every test)', value: '', spellcheck: 'false', onInput: () => rememberTags() });
  const tagChips = h('div', { class: 'actions' });
  const speedSel = ui.select([['watch', 'Watch each step'], ['full', 'Full speed']], { value: saved.speed || 'watch', onChange: () => remember('speed', speedSel.value) });

  // ---- Live tab ----
  const summary = h('span', null, 'Choose what to run, then Run.');
  const bar = h('div', null, ui.splitBar([]));
  const apiCount = ui.count(''), failCount = ui.count('');
  let tagMenu = { tags: [], toggle: () => {} }; // the open project's tags (loadProject fills it)
  const envDot = ui.dot({ tone: 'muted', label: 'Environment' });
  const shotImg = h('img', { class: 'preview', alt: 'The browser as the last UI step left it', hidden: true });
  const shotEmpty = ui.emptyPane({ icon: 'play', title: 'No page yet', text: 'The browser shows here, step by step, once a UI test opens a page.' });
  const shotCaption = h('span', null, 'Waiting for a page');
  const steps = ui.timeline({ role: 'log', 'aria-label': 'Steps', tabindex: '0' });
  steps.classList.add('scroll');
  const latestBody = h('tbody');
  const latest = h('div', { hidden: true }, ui.sectionHead('Latest API calls', null, null), h('table', { class: 'grid' }, latestBody));
  const failures = h('div', { class: 'dlg-after', hidden: true });
  const browserBadge = ui.pill('Live', 'muted');
  const browserCol = ui.browserFrame({ url: 'about:blank', badge: browserBadge, view: [shotEmpty, shotImg], foot: [shotCaption] });
  const browserUrl = browserCol.querySelector('.browser-url');
  const stepsCard = h('section', { class: 'panel run-card' });
  const liveGrid = h('div', { class: 'grid-2 lead' }, browserCol, stepsCard);
  const stepsEmpty = ui.hint('Run the tests: each test and its steps appear here as they run.');
  const live = [stepsEmpty, steps, latest];
  let activeTab = 'live';
  /** The browser shows once a run drives one (a Browser keyword or a screenshot); API runs give the steps the whole width. */
  let usesBrowser = false;
  // beside the steps only: the other tabs (History, Collection…) take the whole width
  const liveFor = () => { const two = usesBrowser && activeTab === 'live'; browserCol.hidden = !two; liveGrid.classList.toggle('grid-2', two); liveGrid.classList.toggle('lead', two); };
  liveFor();
  /** A failed test: its error and, for UI tests, the screen at the moment it failed. */
  const addFailure = (e, runId) => {
    failCount.textContent = String((Number(failCount.textContent) || 0) + 1);
    if (failures.hidden) { failures.hidden = false; noFailures.hidden = true; failures.replaceChildren(ui.sectionHead('Failures', run && run.meta && run.meta.kind === 'collection' ? 'what each failed request answered' : usesBrowser ? 'the screen when each UI test failed' : 'what each failed test said', null)); }
    const img = h('img', { class: 'preview', alt: `The browser when "${e.name}" failed`, hidden: true });
    failures.append(ui.result('err', 'Failed', `${e.name}`, `${e.suite ? `${e.suite}: ` : ''}${e.message || 'Failed'}`), img);
    if (e.shot) runFile(runId, e.shot).then((url) => { img.src = url; img.hidden = false; }).catch(() => {});
  };

  // ---- API calls tab ----
  const httpBody = h('tbody');
  const httpDetail = h('div', { class: 'dlg-after' });
  const httpEmpty = ui.emptyPane({ title: 'No API calls yet', text: 'Every HTTP call the tests make (RequestsLibrary, requests) is listed here as it happens.' });
  const apiPane = [httpEmpty, h('table', { class: 'grid boxed', hidden: true }, h('thead', null, h('tr', null,
    h('th', { class: 'tight' }, '#'), h('th', null, 'Request'), h('th', null, 'Test'), ...['Status', 'Time'].map((x) => h('th', { class: 'num' }, x)))), httpBody), httpDetail];
  const showHttp = (e, i) => {
    $$('tr', httpBody).forEach((tr) => tr.classList.toggle('on', tr.dataset.i === String(i)));
    const pretty = (t) => { try { return JSON.stringify(JSON.parse(t), null, 2); } catch { return t || ''; } };
    const heads = (o) => Object.entries(o || {}).map(([k, v]) => `${k}: ${v}`).join('\n');
    httpDetail.replaceChildren(
      ui.sectionHead('Request', `${e.method} ${e.url}`, null),
      codeEditor({ value: [heads(e.reqHeaders), e.reqBody ? `\n${pretty(e.reqBody)}` : ''].join('\n').trim(), mode: e.reqBody && /^\s*[[{]/.test(e.reqBody) ? 'json' : 'text', readOnly: true, label: 'Request', cls: 'short', fold: true }),
      ui.sectionHead('Response', e.error ? e.error : `${e.status} ${e.reason || ''} · ${fmtMs(e.ms)}${e.size != null ? ` · ${fmtSize(e.size)}` : ''}`, null),
      e.error ? ui.note(e.error, 'err') : codeEditor({ value: `${heads(e.resHeaders)}\n\n${pretty(e.resBody)}`, mode: /^\s*[[{]/.test(e.resBody || '') ? 'json' : 'text', readOnly: true, label: 'Response', fold: true }));
  };
  const addHttp = (e) => {
    if (http.length >= MAX_HTTP_ROWS) { // a long run: the run log on disk has every call; the page keeps the first ones
      if (http.length === MAX_HTTP_ROWS) { http.push(null); line('ApiMan', `Showing the first ${MAX_HTTP_ROWS.toLocaleString()} API calls; Robot's log has them all.`, 'muted'); }
      return;
    }
    http.push(e);
    const i = http.length - 1;
    apiCount.textContent = String(http.length);
    latest.hidden = false;
    latestBody.prepend(h('tr', null, h('td', { class: 'mono clip', title: e.url }, ui.method(e.method), ' ', e.url.replace(/^https?:\/\/[^/]+/, '') || '/'),
      h('td', { class: 'num' }, e.error ? ui.status(null) : ui.status(e.status, { small: true })), h('td', { class: 'num mono' }, e.ms != null ? fmtMs(e.ms) : '')));
    while (latestBody.childElementCount > 3) latestBody.lastChild.remove();
    apiPane[1].hidden = false; httpEmpty.hidden = true;
    httpBody.append(h('tr', { tabindex: '0', 'data-i': String(i), onclick: () => showHttp(e, i), onkeydown: (ev) => { if (ev.key === 'Enter') showHttp(e, i); } },
      h('td', { class: 'tight' }, String(i + 1)),
      h('td', { class: 'mono clip', title: e.url }, ui.method(e.method), ' ', e.url),
      h('td', null, e.test || '–'),
      h('td', { class: 'num' }, e.error ? ui.status(null) : ui.status(e.status, { small: true })),
      h('td', { class: 'num' }, e.ms != null ? fmtMs(e.ms) : '–')));
  };

  // ---- Variables tab ----
  const keysPane = h('div');
  function renderKeys() {
    if (!project) return;
    setTimeout(markApps, 0);
    const env = envSel.value && !envSel.value.startsWith('file:') ? state.envs[envSel.value] : null;
    const values = new Map((env ? env.values : []).filter((v) => v.enabled !== false).map((v) => [v.key.replace(/[\s_]/g, '').toLowerCase(), v]));
    const missing = project.keys.filter((k) => !values.has(k.name.replace(/[\s_]/g, '').toLowerCase()));
    const secretish = (k) => /pass|secret|token|key/i.test(k);
    keysPane.replaceChildren(...[ // replaceChildren would print a null as "null"
      ui.hint(`Variables this project uses but never defines. They come from the environment you pick (Robot matches names ignoring case, spaces and underscores, so BASE_URL is baseUrl), and Test data can override them for one run.`),
      project.keys.length ? h('table', { class: 'grid boxed' }, h('thead', null, h('tr', null, h('th', null, 'Variable'), h('th', null, 'Used in'), h('th', null, env ? `Value in ${env.name}` : 'Value'))),
        h('tbody', null, ...project.keys.map((k) => {
          const v = values.get(k.name.replace(/[\s_]/g, '').toLowerCase());
          return h('tr', null, h('td', { class: 'mono' }, `\${${k.name}}`), h('td', null, k.files.join(', ')),
            h('td', { class: 'mono' }, v ? (v.type === 'secret' || secretish(k.name) ? '•••' : String(v.value)) : ui.pill(env ? 'Missing' : 'Not set', 'warn')));
        }))) : ui.note('This project defines every variable it uses: nothing to fill in.', 'ok'),
      project.envVars.length ? ui.hint(`It also reads these operating-system environment variables: ${project.envVars.map((x) => `%{${x}}`).join(', ')}.`) : null,
      ui.actions(...[
        env && missing.length ? ui.button({ label: `Add ${missing.length} missing to ${env.name}`, size: 'small', onClick: () => addKeys(env, missing).catch((e) => toast(e.message, 'err')) }) : null,
        !env && !envSel.value && project.keys.length ? ui.button({ label: 'Create an environment with these keys', size: 'small', onClick: () => createEnv().catch((e) => toast(e.message, 'err')) }) : null,
        env ? ui.button({ label: `Edit ${env.name}`, size: 'small', onClick: () => aside(() => editEnvironment(envSel.value)) }) : null,
      ].filter(Boolean))].filter(Boolean));
  }
  /** A live dot after each URL value in the Variables table: is its app answering? */
  async function markApps() {
    const cells = $$('td.mono', keysPane).filter((td) => /^https?:\/\//i.test(td.textContent));
    if (!cells.length) return;
    const res = await api('POST', '/api/robot/apps/check', { urls: cells.map((td) => td.textContent) }).catch(() => []);
    res.forEach((r, i) => cells[i] && cells[i].append(' ', ui.dot({ tone: r.up ? 'ok' : '', label: r.up ? `Answering (${r.status}, ${fmtMs(r.ms)})` : `Not answering: ${r.error || 'no reply'}` })));
  }

  async function addKeys(env, missing) {
    await mutateDoc('environments', envSel.value, (doc) => { doc.values.push(...missing.map((k) => ({ key: k.name, value: '', type: /pass|secret|token|key/i.test(k.name) ? 'secret' : 'default', enabled: true }))); return true; });
    renderKeys();
    toast(`Added ${missing.length} key${missing.length > 1 ? 's' : ''} to ${env.name}: fill in their values.`, 'ok');
    aside(() => editEnvironment(envSel.value));
  }
  async function createEnv() {
    const pr = suite && suite.pair;
    const need = [...project.keys.map((k) => k.name), ...(pr ? collectionVars(pr.cid) : [])];
    const hosts = pr ? collectionHosts(pr.cid) : new Set();
    const existing = hosts.size ? (state.envList.find((e) => envUrls(state.envs[e.id]).some((u) => hosts.has(appKey(u.url)))) || {}).id : null;
    if (existing && state.envs[existing]) { // never a second environment for the same app: use the one pointing at it
      envSel.value = existing; saved.envs[project.id] = existing; remember('envs', saved.envs);
      renderKeys(); renderSuite();
      toast(`Using ${state.envs[existing].name}: it already points at this project's app.`, 'muted');
      return;
    }
    const norm = (k) => String(k).replace(/[\s_]/g, '').toLowerCase(); // Robot ignores case, spaces and _: one key serves both
    const keys = [...new Map(need.map((k) => [norm(k), k])).values()];
    const doc = { name: project.name, values: keys.map((k) => ({ key: k, value: '', type: /pass|secret|token|key/i.test(k) ? 'secret' : 'default', enabled: true })), _postman_variable_scope: 'environment' };
    const id = await backend.environments.create(doc);
    await refreshEnvironments();
    renderEnvPicker();
    fillEnvs();
    envSel.value = id; saved.envs[project.id] = id; remember('envs', saved.envs);
    renderKeys();
    toast(`Created the ${project.name} environment: fill in its values.`, 'ok');
    aside(() => editEnvironment(id));
  }

  /** Another dialog (the environment editor) over Automation: close Automation, open it, and reopen Automation after. */
  async function aside(open) {
    if (mountEl) { await open(); return; } // a section: the editor simply opens over it
    const dlg = $('#dlg');
    const closed = new Promise((r) => dlg.addEventListener('close', r, { once: true }));
    automationWin.aside = true; // coming back: Automation keeps its page address and window
    dlg.close();
    await closed;
    automationWin.aside = false;
    await open();
    openAutomation().catch((e) => toast(e.message, 'err')); // queued: shown when the editor closes
  }

  // ---- Test data tab ----
  const dataEd = codeEditor({ value: dataText, mode: 'json', label: 'Test data for this run (JSON)', onChange: (v) => { dataText = v; remember('data', v); }, cls: 'short' });
  const filesPane = h('div');
  const fileView = h('div', { class: 'dlg-after' });
  function renderFiles() {
    filesPane.replaceChildren(
      ui.sectionHead('Test data files', project.data.length ? `${project.data.length} in ${project.name}` : null, null),
      project.data.length ? h('table', { class: 'grid boxed' }, h('tbody', null, ...project.data.map((f) => h('tr', null,
        h('td', { class: 'mono' }, f.path), h('td', { class: 'num' }, fmtSize(f.size)),
        h('td', { class: 'tight' }, /\.xlsx?$/i.test(f.path) ? ui.hint('Excel: open it in Excel') : ui.button({ label: 'Open', variant: 'ghost', size: 'small', onClick: () => openFile(f.path).catch((e) => toast(e.message, 'err')) })))))) : ui.hint('No JSON, CSV, YAML or XML files in this project.'));
  }
  async function openFile(path) {
    const f = await api('GET', `/api/robot/projects/${encodeURIComponent(project.id)}/file?path=${encodeURIComponent(path)}`);
    let text = f.text;
    const mode = /\.json$/i.test(path) ? 'json' : /\.xml$/i.test(path) ? 'xml' : 'text';
    fileView.replaceChildren(
      ui.toolbar([ui.sectionHead(path, null, null)], [ui.button({ label: 'Save', variant: 'ghost', size: 'small', onClick: async () => {
        try {
          if (mode === 'json') JSON.parse(text);
          await api('PUT', `/api/robot/projects/${encodeURIComponent(project.id)}/file?path=${encodeURIComponent(path)}`, { text });
          toast(`Saved ${path}.`, 'ok');
        } catch (e) { toast(e instanceof SyntaxError ? `${path} isn't valid JSON: ${e.message}` : e.message, 'err'); }
      } })]),
      codeEditor({ value: text, mode, label: path, onChange: (v) => { text = v; }, fold: true }));
  }

  // ---- History tab ----
  const historyPane = h('div');
  let historyUrls = []; // screenshots shown in History: released when it's drawn again or the dialog closes
  const releaseHistory = () => { historyUrls.forEach((u) => u && URL.revokeObjectURL(u)); historyUrls = []; };
  async function renderHistory() {
    releaseHistory();
    const runs = await api('GET', `/api/robot/runs?project=${encodeURIComponent(project.id)}`);
    const done = runs.filter((r) => r.status !== 'running');
    if (!done.length) { historyPane.replaceChildren(ui.emptyPane({ title: 'No runs yet', text: 'Each run is kept here with its report and log: pass rate, what changed, flaky tests.' })); return; }
    const rate = (r) => { const n = (r.passed || 0) + (r.failed || 0); return n ? r.passed / n : 0; };
    const dur = (r) => (r.ended && r.started ? Math.round((r.ended - r.started) * 1000) : 0);
    const same = (a, b) => a.kind === b.kind && a.target === b.target && (a.test || '') === (b.test || '') && (a.include || '') === (b.include || '');
    // every test across runs (newest first): its results, times, and the screen of its latest failure
    const byTest = new Map();
    for (const r of done) for (const t of r.tests || []) {
      const k = testKey(t);
      const e = byTest.get(k) || { key: k, name: t.name, suite: t.suite, results: [], ms: [], lastFail: null };
      e.results.push({ status: t.status, run: r });
      if (t.ms != null) e.ms.push(t.ms);
      if (t.status === 'FAIL' && !e.lastFail) e.lastFail = { run: r, message: t.message, shot: t.shot };
      byTest.set(k, e);
    }
    // since the last comparable run (same kind and same selection): what broke, what got fixed, what got slower
    const latest = done[0];
    const prev = done.slice(1).find((r) => same(r, latest));
    const now = new Map((latest.tests || []).map((t) => [testKey(t), t]));
    const before = new Map(((prev && prev.tests) || []).map((t) => [testKey(t), t]));
    const broke = [...now.values()].filter((t) => t.status === 'FAIL' && (before.get(testKey(t)) || {}).status === 'PASS');
    const fixed = [...now.values()].filter((t) => t.status === 'PASS' && (before.get(testKey(t)) || {}).status === 'FAIL');
    const slower = [...now.values()].filter((t) => { const b = before.get(testKey(t)); return b && t.status === 'PASS' && t.ms != null && b.ms != null && t.ms > b.ms * 1.5 && t.ms - b.ms > 100; });
    const badge = (e) => {
      const st = e.results.map((x) => x.status).filter((x) => x === 'PASS' || x === 'FAIL');
      if (broke.some((t) => testKey(t) === e.key)) return ui.pill('New failure', 'err');
      if (fixed.some((t) => testKey(t) === e.key)) return ui.pill('Fixed', 'ok');
      if (st.includes('PASS') && st.includes('FAIL')) return ui.pill('Flaky', 'warn');
      if (st.length && st.every((x) => x === 'FAIL')) return ui.pill('Failing', 'err');
      return null;
    };
    const order = (e) => (e.results[0].status === 'FAIL' ? 0 : badge(e) ? 1 : 2);
    const tests = [...byTest.values()].sort((a, b) => order(a) - order(b) || a.suite.localeCompare(b.suite) || a.name.localeCompare(b.name));
    const shownTests = tests.slice(0, 300);
    const flakyN = tests.filter((e) => { const st = e.results.map((x) => x.status); return st.includes('PASS') && st.includes('FAIL'); }).length;
    const total = done.reduce((a, r) => a + (r.passed || 0) + (r.failed || 0), 0);
    const passed = done.reduce((a, r) => a + (r.passed || 0), 0);
    const chartRuns = done.slice(0, 40).reverse();
    const gallery = (latest.tests || []).filter((t) => t.status === 'FAIL').slice(0, 12);
    const runLabel = (r) => `${r.kind === 'collection' ? 'API · ' : ''}${r.target === '.' ? 'Everything' : r.target}${r.test ? ` › ${r.test}` : ''}${r.include ? ` [${r.include}]` : ''}`;
    historyPane.replaceChildren(...[
      ui.meta([
        h('span', null, ui.value(String(done.length)), done.length === 1 ? ' run' : ' runs'),
        h('span', null, 'Pass rate ', ui.value(total ? `${Math.round((passed / total) * 100)}%` : '–', passed === total ? 'ok' : 'warn')),
        h('span', null, 'Average run ', ui.value(fmtMs(Math.round(done.reduce((a, r) => a + dur(r), 0) / done.length)))),
        h('span', null, ui.value(String(tests.length)), ' tests'),
        h('span', null, ui.value(String(flakyN), flakyN ? 'warn' : 'muted'), flakyN === 1 ? ' flaky test' : ' flaky tests'),
        h('span', null, 'API calls ', ui.value(String(done.reduce((a, r) => a + (r.http || 0), 0)))),
      ]),
      ui.sectionHead('Since the last run', prev ? `${runLabel(latest)}, ${whenPair(latest.started, prev.started)}` : `${runLabel(latest)}: no earlier run of the same selection to compare with`, null),
      prev ? (broke.length || fixed.length || slower.length ? h('div', null,
        ...broke.map((t) => ui.result('err', 'New failure', t.name, t.suite)),
        ...fixed.map((t) => ui.result('ok', 'Fixed', t.name, t.suite)),
        ...slower.map((t) => ui.result('warn', 'Slower', t.name, `${t.suite}: ${fmtMs(before.get(testKey(t)).ms)} → ${fmtMs(t.ms)}`)))
        : ui.note('Nothing changed: the same tests passed and failed, at about the same speed.', 'ok')) : null,
      gallery.length ? ui.sectionHead('Failures in the last run', gallery.some((t) => t.shot) ? 'the screen when each failed; replay a test step by step' : null, null) : null,
      gallery.length ? h('div', { class: 'cards' }, ...gallery.map((t) => {
        const img = h('img', { class: 'preview', alt: `The screen when "${t.name}" failed`, hidden: true });
        if (t.shot) runFile(latest.id, t.shot).then((url) => { historyUrls.push(url); img.src = url; img.hidden = false; }).catch(() => {});
        return ui.card({ title: t.name, badge: ui.pill('Failed', 'err'), body: [ui.hint(t.suite, { oneLine: true }), img, ui.hint(t.message || 'Failed')],
          actions: latest.kind === 'collection' ? [] : [ // API runs have no screens or Robot log
            ui.button({ label: 'Replay', size: 'small', onClick: () => replay(latest, t).catch((e) => toast(e.message, 'err')) }),
            ui.button({ label: 'Log', size: 'small', onClick: () => showRobotPage(latest.id, 'log.html') })] });
      })) : null,
      ui.sectionHead('Tests', `${tests.length > shownTests.length ? `the first ${shownTests.length} of ${tests.length}; ` : ''}last 10 results, oldest to newest`, null),
      h('table', { class: 'grid boxed' }, h('thead', null, h('tr', null, h('th', null, 'Test'), h('th', null, 'Last 10'), h('th', { class: 'num' }, 'Passed'), h('th', { class: 'num' }, 'Average'), h('th', { class: 'tight' }, ''))),
        h('tbody', null, ...shownTests.map((e) => {
          const runsOf = e.results.slice(0, 10).reverse();
          const n = e.results.filter((x) => x.status === 'PASS' || x.status === 'FAIL');
          const avg = e.ms.length ? Math.round(e.ms.reduce((a, b) => a + b, 0) / e.ms.length) : null;
          return h('tr', null,
            h('td', null, e.name, h('div', { class: 'hint' }, e.suite)),
            h('td', null, ui.dots(runsOf.map((x) => ({ tone: x.status === 'PASS' ? 'ok' : x.status === 'FAIL' ? 'err' : 'muted', label: `${fmtWhen(x.run.started)}: ${x.status}` })), { label: `Last ${runsOf.length} results` })),
            h('td', { class: 'num' }, n.length ? `${Math.round((n.filter((x) => x.status === 'PASS').length / n.length) * 100)}%` : '–'),
            h('td', { class: 'num' }, avg != null ? fmtMs(avg) : '–'),
            h('td', { class: 'tight' }, badge(e)));
        }))),
      ui.sectionHead('Pass rate per run', `last ${chartRuns.length}, oldest first`, null),
      ui.chart(chartRuns.map((r) => ({ value: rate(r) || 0.02, tone: runTone(r.status), title: `${fmtWhen(r.started)} · ${runLabel(r)}: ${r.passed || 0} passed, ${r.failed || 0} failed` })), { label: 'Pass rate per run' }),
      ui.sectionHead('Duration per run', null, null),
      ui.chart(chartRuns.map((r) => ({ value: dur(r) / Math.max(1, ...chartRuns.map(dur)), tone: 'muted', title: `${fmtWhen(r.started)}: ${fmtMs(dur(r))}` })), { label: 'Duration per run' }),
      ui.sectionHead('Runs', null, null),
      h('table', { class: 'grid boxed' }, h('thead', null, h('tr', null, h('th', null, 'Started'), h('th', null, 'Ran'), h('th', { class: 'desktop-only' }, 'Environment'), h('th', null, 'Result'), h('th', { class: 'num desktop-only' }, 'Time'), h('th', { class: 'tight' }, ''))),
        h('tbody', null, ...done.map((r) => h('tr', null,
          h('td', null, fmtWhen(r.started)),
          h('td', { class: 'mono clip', title: runLabel(r) }, r.kind === 'collection' ? ui.pill('API', 'muted') : null, r.kind === 'collection' ? ' ' : null,
            [r.target === '.' ? 'Everything' : r.target, r.test && ` › ${r.test}`, r.include && ` [${r.include}]`].filter(Boolean).join('')),
          h('td', { class: 'desktop-only' }, r.env || '–'),
          h('td', null, rowState(r.status === 'stopped' ? 'Stopped' : r.status === 'passed' ? 'Passed' : r.failed ? `${r.failed} failed` : 'Error', runTone(r.status)), ' ', `${r.passed || 0} passed`),
          h('td', { class: 'num desktop-only' }, fmtMs(dur(r))),
          h('td', { class: 'tight' }, ui.button({ label: 'Show', size: 'small', onClick: () => follow(r.id, true) }),
            r.kind === 'collection' ? null : ui.button({ label: 'Report', variant: 'ghost', size: 'small', cls: 'desktop-only', onClick: () => showRobotPage(r.id, 'report.html') }),
            r.kind === 'collection' ? null : ui.button({ label: 'Log', variant: 'ghost', size: 'small', cls: 'desktop-only', onClick: () => showRobotPage(r.id, 'log.html') })))))),
    ].filter(Boolean));
  }
  /** Replay one test of a run, frame by frame: every screen the live view showed, with the step that made it. */
  async function replay(runMeta, t) {
    const res = await api('GET', `/api/robot/runs/${encodeURIComponent(runMeta.id)}?from=0`);
    // by the test's file and name when the run recorded them: two tests with the same name never mix
    const mine = (e) => (t.key && e.tid ? e.tid === t.key : (e.t === 'test_end' ? e.name : e.test) === t.name);
    const frames = res.events.filter((e) => e.shot && mine(e))
      .map((e) => ({ shot: e.shot, step: e.t === 'test_end' ? `${t.name} ended: ${e.status}${e.message ? `, ${e.message}` : ''}` : `${e.lib ? `${e.lib}.` : ''}${e.name}`, fail: e.status === 'FAIL' }));
    if (!frames.length) { toast('No screens were captured for this test (it never opened a page).', 'muted'); return; }
    const urls = new Map();
    const img = h('img', { class: 'preview', alt: `${t.name}, replayed` });
    const caption = ui.hint('');
    const slider = ui.input({ type: 'range', min: '0', max: String(frames.length - 1), step: '1', value: String(frames.length - 1), 'aria-label': 'Step' });
    const show = async (i) => {
      const f = frames[i];
      if (!urls.has(f.shot)) { const u = await runFile(runMeta.id, f.shot).catch(() => ''); urls.set(f.shot, u); historyUrls.push(u); }
      img.src = urls.get(f.shot);
      caption.textContent = `Step ${i + 1} of ${frames.length}: ${f.step}`;
      slider.value = String(i);
    };
    slider.addEventListener('input', () => show(Number(slider.value)));
    const step = (d) => show(Math.max(0, Math.min(frames.length - 1, Number(slider.value) + d)));
    historyPane.replaceChildren(
      ui.toolbar([ui.button({ label: 'Back to history', variant: 'ghost', size: 'small', onClick: () => renderHistory().catch((e) => toast(e.message, 'err')) }),
        ui.sectionHead(`Replay: ${t.name}`, `${fmtWhen(runMeta.started)} · ${frames.length} screens`, null)], [
        ui.button({ label: 'Previous', variant: 'ghost', size: 'small', onClick: () => step(-1) }),
        ui.button({ label: 'Next', variant: 'ghost', size: 'small', onClick: () => step(1) })]),
      ui.field(null, slider), caption, img);
    await show(frames.length - 1); // start on the moment it failed
  }
  // =========================== Reports: every run's reports, and the last two runs side by side ===========================
  const reportsPane = h('div');
  const comparePane = h('div');
  const reportsView = h('div'); // a report open in the Reports tab (its list comes back with Back)
  /** A run's events, all of them (the server pages them). */
  async function runEvents(id) {
    let events = [], from = 0, meta = null;
    for (let i = 0; i < 200; i++) {
      const r = await api('GET', `/api/robot/runs/${encodeURIComponent(id)}?from=${from}`);
      events = events.concat(r.events); meta = r.meta;
      if (!r.events.length || r.next === from) break;
      from = r.next;
    }
    return { meta, events };
  }
  const fileName = (meta, what, ext) => `${String(meta.projectName || meta.project || 'run').replace(/[^\w.-]+/g, '-')}-${what}-${new Date((meta.started || 0) * 1000).toISOString().slice(0, 16).replace(/[:T]/g, '-')}.${ext}`;
  /** Make a report (ReportWright) and save it, or show its HTML in the tab. */
  async function makeReport(defOf, meta, what, format, show = false) {
    toast(show ? 'Making the report…' : `Making the ${FORMATS.find((f) => f.key === format).label} report…`, 'muted');
    const { data, type, ext } = await exportReport(await defOf(), show ? 'html' : format, location.href);
    if (show) {
      // the report's own page, sandboxed: its Pages/Tables switch runs, but it can't reach ApiMan's API or storage
      reportsView.replaceChildren(
        ui.toolbar([ui.button({ label: '‹ All reports', variant: 'ghost', size: 'small', onClick: () => { reportsView.replaceChildren(); reportsList.hidden = false; } }),
          ui.sectionHead(what === 'compare' ? 'The last two runs' : 'Run report', when(meta.started), null)],
        [downloadMenu(defOf, meta, what)]),
        h('iframe', { class: 'preview tall themed', sandbox: 'allow-scripts', srcdoc: data, title: 'Report' }));
      reportsList.hidden = true;
      if (activeTab !== 'reports') $$('[role="tab"]', tabBar).find((b) => b.textContent.trim().startsWith('Reports'))?.click();
      return;
    }
    download(fileName(meta, what, ext), new Blob([data], { type }));
    toast('Report saved', 'ok');
  }
  const when = (t) => (t ? new Date(t * 1000).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' }) : ''); // to the second: runs a minute apart stay apart
  const downloadMenu = (defOf, meta, what) => ui.button({ label: 'Download', icon: 'download', variant: 'ghost', size: 'small', 'aria-haspopup': 'menu',
    onClick: (e) => showMenu(e.currentTarget, FORMATS.map((f) => ({ label: f.label, onClick: () => makeReport(defOf, meta, what, f.key).catch((err) => toast(err.message, 'err')) }))) });
  const reportsList = h('div');
  async function renderReports() {
    reportsView.replaceChildren(); reportsList.hidden = false;
    const runs = (await api('GET', `/api/robot/runs?project=${encodeURIComponent(project.id)}`)).filter((r) => r.status !== 'running').slice(0, 30);
    if (!runs.length) { reportsList.replaceChildren(ui.emptyPane({ icon: 'doc', title: 'No reports yet', text: 'Each run gets a report here: view it, or save it as PDF, Excel, Word, PowerPoint, HTML or CSV.' })); return; }
    const builder = (startFrom = null) => {
      reportsList.hidden = true;
      openBuilder({ container: reportsView, projectName: project.name, startFrom,
        back: () => { reportsView.replaceChildren(); reportsList.hidden = false; },
        getRuns: async (n) => Promise.all(runs.slice(0, n).map((r) => runEvents(r.id))) });
    };
    const saved = reportTemplates();
    reportsList.replaceChildren(
      ui.toolbar([ui.sectionHead('Your own report', 'pick the runs, sections, columns and filters: preview it, save it as PDF, Excel, Word, PowerPoint, HTML or CSV', null)], [
        saved.length ? ui.button({ label: 'Templates', variant: 'ghost', size: 'small', 'aria-haspopup': 'menu', onClick: (e) => showMenu(e.currentTarget, saved.map((t) => ({ label: t.name, onClick: () => builder(t) }))) }) : null,
        ui.button({ label: 'Build a report', icon: 'plus', size: 'small', onClick: () => builder() })].filter(Boolean)),
      ui.panel({ title: 'Reports', sub: 'every run, newest first: made with ReportWright, or Robot Framework\'s own', flush: true,
      body: h('table', { class: 'grid' }, h('thead', null, h('tr', null, h('th', null, 'Run'), h('th', { class: 'tight' }, 'Result'), h('th', { class: 'tight wide' }, 'Tests'),
        h('th', { class: 'tight wide' }, 'Trigger'), h('th', { class: 'tight' }, ''))),
      h('tbody', null, ...runs.map((r) => {
        const defOf = async () => { const { meta, events } = await runEvents(r.id); return runReportDef(meta, events); };
        return h('tr', null,
          h('td', null, when(r.started), h('span', { class: 'hint' }, r.env ? ` · ${r.env}` : '')),
          h('td', { class: 'tight' }, rowState(r.status === 'passed' ? 'Passed' : r.status === 'stopped' ? 'Stopped' : r.failed ? `${r.failed} failed` : 'Failed', runTone(r.status))),
          h('td', { class: 'tight wide' }, `${r.passed || 0} passed, ${r.failed || 0} failed`),
          h('td', { class: 'tight wide' }, TRIGGER_NAMES[r.trigger] || (r.kind === 'collection' ? 'Collection run' : 'Manual')),
          h('td', { class: 'tight' },
            ui.button({ label: 'View', size: 'small', onClick: () => makeReport(defOf, r, 'run', 'html', true).catch((e) => toast(e.message, 'err')) }), ' ',
            downloadMenu(defOf, r, 'run'),
            r.kind === 'collection' ? null : ui.button({ label: 'Robot report', variant: 'ghost', size: 'small', cls: 'wide', onClick: () => showRobotPage(r.id, 'report.html', true) }),
            r.kind === 'collection' ? null : ui.button({ label: 'Log', variant: 'ghost', size: 'small', cls: 'wide', onClick: () => showRobotPage(r.id, 'log.html', true) })));
      }))) }));
  }
  reportsPane.append(reportsList, reportsView);
  async function renderCompare() {
    const runs = (await api('GET', `/api/robot/runs?project=${encodeURIComponent(project.id)}`)).filter((r) => r.status !== 'running');
    if (runs.length < 2) { comparePane.replaceChildren(ui.emptyPane({ icon: 'compare', title: runs.length ? 'One run so far' : 'No runs yet', text: 'Run the project twice: this tab shows what broke, what got fixed and what got slower between the last two runs.' })); return; }
    const [b, a] = await Promise.all([runEvents(runs[0].id), runEvents(runs[1].id)]);
    const rows = compareRows(b.events, a.events);
    const defOf = async () => compareReportDef(b.meta, b.events, a.meta, a.events);
    const n = (c) => rows.filter((r) => r.change === c).length;
    const tone = { Broke: 'err', Fixed: 'ok', Slower: 'warn', New: '', Gone: 'muted', Faster: 'ok', Same: 'muted' };
    const pillFor = (st) => (st === 'Failed' ? rowState('Failed', 'err') : st === 'Passed' ? rowState('Passed', 'ok') : st === '–' ? ui.hint('–') : rowState(st, 'muted'));
    comparePane.replaceChildren(
      ui.toolbar([ui.sectionHead('The last two runs', `${when(a.meta.started)} → ${when(b.meta.started)}`, null)],
        [ui.button({ label: 'View report', size: 'small', onClick: () => makeReport(defOf, b.meta, 'compare', 'html', true).catch((e) => toast(e.message, 'err')) }), downloadMenu(defOf, b.meta, 'compare')]),
      ui.stats(
        ui.stat({ label: 'Broke', value: n('Broke'), tone: n('Broke') ? 'err' : '', sub: 'passed before, failed now' }),
        ui.stat({ label: 'Fixed', value: n('Fixed'), tone: n('Fixed') ? 'ok' : '', sub: 'failed before, passed now' }),
        ui.stat({ label: 'Slower', value: n('Slower'), tone: n('Slower') ? 'warn' : '', sub: 'over 1.5× the time before' }),
        ui.stat({ label: 'New or gone', value: n('New') + n('Gone'), sub: 'tests added or removed' })),
      ui.panel({ title: 'Every test', sub: 'changes first', flush: true,
        body: h('table', { class: 'grid' }, h('thead', null, h('tr', null, h('th', null, 'Test'), h('th', { class: 'tight' }, 'Before'), h('th', { class: 'tight' }, 'After'),
          h('th', { class: 'tight' }, 'Change'), h('th', { class: 'num wide' }, 'Time before'), h('th', { class: 'num wide' }, 'Time after'))),
        h('tbody', null, ...rows.map((r) => h('tr', null,
          h('td', { class: 'clip', title: `${r.suite} › ${r.test}${r.message ? `: ${r.message}` : ''}` }, r.test, h('div', { class: 'hint' }, r.message || r.suite)),
          h('td', { class: 'tight' }, pillFor(r.before)), h('td', { class: 'tight' }, pillFor(r.after)),
          h('td', { class: 'tight' }, r.change === 'Same' ? ui.hint('Same') : rowState(r.change, tone[r.change])),
          h('td', { class: 'num wide' }, r.timeBefore), h('td', { class: 'num wide' }, r.timeAfter))))) }));
  }

  async function showRobotPage(runId, name, inReports = false) {
    try {
      const html = await runFile(runId, name, 'text');
      if (inReports) { // from the Reports tab: shown there, with a way back to the list
        reportsView.replaceChildren(
          ui.toolbar([ui.button({ label: '‹ All reports', variant: 'ghost', size: 'small', onClick: () => { reportsView.replaceChildren(); reportsList.hidden = false; } }),
            ui.sectionHead(name === 'log.html' ? 'Robot log' : 'Robot report', runId, null)], []),
          h('iframe', { class: 'preview tall', sandbox: 'allow-scripts', srcdoc: html, title: name }));
        reportsList.hidden = true;
        return;
      }
      // Robot's own page, here in the History tab and sandboxed: its scripts run, but it can't reach ApiMan's API or storage
      historyPane.replaceChildren(
        ui.toolbar([ui.button({ label: 'Back to history', variant: 'ghost', size: 'small', onClick: () => renderHistory().catch((e) => toast(e.message, 'err')) }),
          ui.sectionHead(name === 'log.html' ? 'Robot log' : 'Robot report', runId, null)], []),
        h('iframe', { class: 'preview tall', sandbox: 'allow-scripts', srcdoc: html, title: name }));
    } catch (e) { toast(e.message, 'err'); }
  }

  // =========================== Dashboard: every project at a glance, the home of Automation ===========================
  const dash = h('div', { class: 'auto-dash' });
  const projectView = h('div', { hidden: true });
  const linkIn = ui.input({ code: true, placeholder: '~/work/office-tests', spellcheck: 'false', autocomplete: 'off' });
  const linkForm = h('div', { hidden: true },
    ui.field('Project folder on this computer', linkIn, { hint: 'Any folder with Robot Framework tests. It runs where it is: nothing is copied.' }),
    ui.actions(ui.button({ label: 'Link folder', size: 'small', onClick: () => linkFolder().catch((e) => toast(e.message, 'err')) }),
      ui.button({ label: 'Cancel', size: 'small', onClick: () => { linkForm.hidden = true; } })));
  linkIn.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); linkFolder().catch((err) => toast(err.message, 'err')); } });
  const zipIn = ui.input({ type: 'file', accept: '.zip,application/zip', hidden: true, 'aria-label': 'Project zip' });
  zipIn.addEventListener('change', () => importZip().catch((e) => toast(e.message, 'err')));
  async function linkFolder() {
    if (!linkIn.value.trim()) { linkIn.focus(); return; }
    await api('POST', '/api/robot/links', { path: linkIn.value.trim() });
    toast('Linked: it runs from its own folder.', 'ok');
    linkIn.value = ''; linkForm.hidden = true;
    await renderDashboard();
  }
  async function importZip() {
    const f = zipIn.files[0];
    zipIn.value = '';
    if (!f) return;
    if (f.size > 36 * 1024 * 1024) throw new Error('That zip is too large (limit 36 MB).');
    const bytes = new Uint8Array(await f.arrayBuffer());
    let bin = '';
    for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    const res = await api('POST', '/api/robot/import', { name: f.name, data: btoa(bin) });
    toast(`Imported ${res.name} into your data folder.`, 'ok');
    await renderDashboard();
  }
  async function refreshProjects() {
    projects = await api('GET', '/api/robot/projects');
    projSel.replaceChildren(...ui.select(projects.map((x) => [x.id, x.name]), { value: projSel.value }).childNodes);
  }
  const showDashboard = () => { projectView.hidden = true; dash.hidden = false; setRunButton(false); renderDashboard().catch((e) => toast(e.message, 'err')); };
  /** The server refused a run because another is going (from History's Show, another window…): show that one instead. */
  async function showGoing(err) {
    if (!/Another run is going/.test(err.message)) return false;
    const going = (await api('GET', '/api/robot/runs')).find((r) => r.status === 'running');
    if (!going) return false;
    toast('Another run is going: showing it.', 'warn');
    if (going.project !== (project && project.id) && projects.some((x) => x.id === going.project)) await openProject(going.project);
    $$('[role="tab"]', tabBar)[0].click();
    follow(going.id).catch(() => {});
    return true;
  }
  async function openProject(id, runNow = false) {
    projSel.value = id; remember('project', id);
    dash.hidden = true; projectView.hidden = false; setRunButton(false);
    requestAnimationFrame(() => fitTabs(tabBar)); // measured now that it's visible: a More menu on a phone
    await loadProject();
    if (runNow) { await start(); return; }
    // nothing of this project on screen yet: its last run, so the steps and results aren't blank
    if (!run || !run.meta || run.meta.project !== id) {
      const last = (await api('GET', `/api/robot/runs?project=${encodeURIComponent(id)}`).catch(() => []))[0];
      if (last && projSel.value === id) follow(last.id, true).catch(() => {});
    }
  }
  async function renderDashboard() {
    const [rows] = await Promise.all([api('GET', '/api/robot/dashboard'), refreshProjects()]);
    const allUrls = [...new Set(state.envList.flatMap((e) => envUrls(state.envs[e.id]).map((u) => u.url)))];
    const [checks, scan] = await Promise.all([
      allUrls.length ? api('POST', '/api/robot/apps/check', { urls: allUrls }).catch(() => []) : [],
      api('GET', '/api/robot/apps/scan').catch(() => [])]);
    const up = new Map(checks.map((c) => [c.url, c]));
    const tests = rows.reduce((a, r) => a + (r.tests || 0), 0);
    const lastRuns = rows.map((r) => r.runs[0]).filter(Boolean);
    const allRuns = rows.flatMap((r) => r.runs).filter((r) => r.status !== 'running');
    const passedRuns = allRuns.filter((r) => r.status === 'passed').length;
    const anyRunning = rows.some((r) => r.runs.some((x) => x.status === 'running'));
    await Promise.all(state.colList.map((c) => withCol(c.id).catch(() => null)));
    const pairs = new Map(rows.filter((r) => !r.error).map((r) => [r.id, pairFor(r, saved.pairs)]));
    const envFor = (r) => {
      const pr = pairs.get(r.id);
      const id = saved.envs[r.id] ?? bestEnv([...(r.keys || []), ...(pr ? collectionVars(pr.cid) : [])], { hosts: pr ? collectionHosts(pr.cid) : null });
      return id && !id.startsWith('file:') ? state.envs[id] : null;
    };
    const runDur = (x) => (x.ended && x.started ? Math.max(0, Math.round((x.ended - x.started) * 1000)) : 0);
    const ago = (ts) => { const sec = Math.max(0, Date.now() / 1000 - (ts || 0)); return sec < 60 ? 'just now' : sec < 3600 ? `${Math.round(sec / 60)} min ago` : sec < 86400 ? `${Math.round(sec / 3600)} h ago` : `${Math.round(sec / 86400)} d ago`; };
    const shareOf = (x) => { const n = (x.passed || 0) + (x.failed || 0); return n ? (x.passed || 0) / n : 0; };
    const rateTone = (f) => (f === 1 ? 'ok' : f >= 0.7 ? 'warn' : 'err');
    const resultPill = (x) => rowState(x.status === 'passed' ? 'Passed' : x.status === 'stopped' ? 'Stopped' : x.failed ? `${x.failed} failed` : 'Error', runTone(x.status));
    /** One project as a table row: what it is, its last run, its trend, pass rate, average time, environment, actions. */
    const projectRow = (r) => {
      const last = r.runs.find((x) => x.status !== 'running');
      const running = r.runs.find((x) => x.status === 'running');
      const env = envFor(r);
      const urls = envUrls(env);
      const runs = r.runs.filter((x) => x.status !== 'running').slice(0, 20).reverse();
      const passedN = runs.filter((x) => x.status === 'passed').length;
      const f = runs.length ? passedN / runs.length : 0;
      const avg = runs.length ? Math.round(runs.reduce((a, x) => a + runDur(x), 0) / runs.length) : 0;
      const pr = pairs.get(r.id);
      const envUp = urls.length > 0 && urls.every((u) => (up.get(u.url) || {}).up);
      return h('tr', null,
        h('td', { class: 'clip', title: r.linked ? `${r.name}: ${r.path}` : r.name }, h('div', null, r.name, r.linked ? ' ' : null, r.linked ? ui.pill('Linked', 'muted') : null),
          h('div', { class: 'hint' }, r.error || `${r.tests || 0} test${(r.tests || 0) === 1 ? '' : 's'} · ${r.suites || 0} suite${(r.suites || 0) === 1 ? '' : 's'}${r.tags && r.tags.length ? ` · ${r.tags.slice(0, 3).join(', ')}` : ''}`)),
        h('td', { class: 'tight' }, h('div', { class: 'rate' }, running ? rowState('Running', 'live') : last ? resultPill(last) : rowState('Not run', 'muted'),
          last ? h('span', { class: 'hint wide' }, ago(last.started)) : null)),
        h('td', { class: 'tight wide' }, runs.length ? h('div', { class: 'rate' }, ui.ring(f, { tone: rateTone(f), text: false, label: `${passedN} of ${runs.length} recent runs passed` }), ui.value(`${Math.round(f * 100)}%`, rateTone(f))) : ui.hint('–')),
        h('td', { class: 'num wide' }, runs.length ? fmtMs(avg) : '–'),
        h('td', { class: 'tight wide' }, env ? h('div', null, ui.dot({ tone: envUp ? 'ok' : 'err', label: envUp ? 'Answering' : 'Not answering' }), ' ', env.name) : ui.hint('No environment')),
        h('td', { class: 'tight wide' }, pr ? h('div', null, (state.colList.find((c) => c.id === pr.cid) || {}).name || '', h('span', { class: 'hint' }, ` · ${pr.covered.size}/${pr.total} requests`)) : ui.hint('none')),
        h('td', { class: 'tight' },
          running || anyRunning || r.error ? null : ui.button({ label: 'Run', size: 'small', onClick: () => openProject(r.id, true).catch((e) => toast(e.message, 'err')) }),
          ' ',
          ui.button({ label: running ? 'Show run' : 'Open', variant: 'ghost', size: 'small', onClick: () => openProject(r.id).then(() => running && follow(running.id)).catch((e) => toast(e.message, 'err')) }),
          pr || r.linked ? ui.iconButton('dots', `More for ${r.name}`, (e) => showMenu(e.currentTarget, [
            running || anyRunning || r.error || !pr ? null : { label: 'Run API (the paired collection with this project\'s test data)', onClick: () => openProject(r.id).then(() => loadSuiteDataNow()).then(() => runSuite()).catch((err) => toast(err.message, 'err')) },
            r.linked ? { label: 'Unlink', onClick: async () => {
              try { await api('DELETE', `/api/robot/links/${encodeURIComponent(r.id)}`); } catch (err) { toast(err.message, 'err'); return; }
              toast(`Unlinked ${r.name}: its folder and runs are untouched.`, 'muted');
              await renderDashboard();
            } } : null,
          ].filter(Boolean)), { size: 'small', 'aria-haspopup': 'menu' }) : null));
    };
    const appRows = scan.filter((a) => a.up);
    const finished = (r) => r.runs.filter((x) => x.status !== 'running');
    // ---- what needs attention: flaky projects, slower runs, failing projects, apps down, collections not paired ----
    const flaky = rows.map((r) => { const last = finished(r).slice(0, 10); const p = last.filter((x) => x.status === 'passed').length; return { r, p, f: last.length - p, n: last.length }; })
      .filter((x) => x.p && x.f);
    const slower = rows.map((r) => { const [a, b] = finished(r); return a && b && runDur(b) ? { r, was: runDur(b), now: runDur(a) } : null; })
      .filter((x) => x && x.now > x.was * 1.5 && x.now - x.was > 200);
    const failing = rows.filter((r) => { const l = finished(r)[0]; return l && l.status !== 'passed' && l.status !== 'stopped'; });
    const envDown = rows.map((r) => { const env = envFor(r); const urls = envUrls(env); const down = urls.filter((u) => up.has(u.url) && !up.get(u.url).up); return env && down.length ? { r, env, down } : null; }).filter(Boolean);
    const paired = new Set([...pairs.values()].filter(Boolean).map((x) => x.cid));
    const projectsOk = rows.filter((r) => !r.error);
    const unpaired = projectsOk.length ? state.colList.filter((c) => !paired.has(c.id)) : [];
    const pairSelect = (c) => ui.select([['', 'Pair with…'], ...projectsOk.map((r) => [r.id, r.name])], { size: 'small', 'aria-label': `Pair ${c.name} with a project`,
      onChange: (e) => { const v = e.target.value; if (!v) return; saved.pairs[v] = c.id; remember('pairs', saved.pairs); toast(`Paired ${c.name} with ${projectsOk.find((r) => r.id === v).name}.`, 'ok'); renderDashboard().catch((err) => toast(err.message, 'err')); } });
    const open = (id, then) => () => openProject(id).then(then).catch((e) => toast(e.message, 'err'));
    const attention = [
      ...failing.map((r) => { const l = finished(r)[0]; return ui.panelRow({ tag: 'Failing', tone: 'err', title: r.name, text: `${l.failed || 0} failed, ${l.passed || 0} passed · ${ago(l.started)}`,
        action: ui.button({ label: 'Show run', size: 'small', onClick: open(r.id, () => follow(l.id, true)) }) }); }),
      ...flaky.map(({ r, p, f, n }) => ui.panelRow({ tag: 'Flaky', tone: 'warn', title: r.name, text: `passed ${p}, failed ${f} of the last ${n} runs`,
        action: ui.button({ label: 'Open history', size: 'small', onClick: open(r.id, () => { const t = $$('[role="tab"]', tabBar).find((b) => b.textContent.trim().startsWith('History')); if (t) t.click(); }) }) })),
      ...slower.map(({ r, was, now }) => ui.panelRow({ tag: 'Slower', tone: 'warn', title: r.name, text: `${fmtMs(was)} → ${fmtMs(now)} since the previous run`,
        action: ui.button({ label: 'Open', size: 'small', onClick: open(r.id) }) })),
      ...envDown.map(({ r, env, down }) => ui.panelRow({ tag: 'Down', tone: 'err', title: `${env.name} is not answering`, text: `${r.name} uses it · ${down.map((u) => u.url.replace(/^https?:\/\//, '')).join(', ')}`,
        action: ui.button({ label: 'Check again', size: 'small', onClick: () => renderDashboard().catch((e) => toast(e.message, 'err')) }) })),
      ...unpaired.map((c) => ui.panelRow({ tag: 'Unpaired', title: `${c.name} has no Robot project`, text: state.cols[c.id] ? `${plural(countRequests(state.cols[c.id].item), 'request')} that no test data covers` : '', action: pairSelect(c) })),
    ];
    // ---- the numbers that matter ----
    const weekRuns = allRuns.filter((x) => Date.now() / 1000 - (x.started || 0) < 7 * 86400);
    const weekPassed = weekRuns.filter((x) => x.status === 'passed').length;
    const weekRate = weekRuns.length ? weekPassed / weekRuns.length : 0;
    const avgAll = allRuns.length ? Math.round(allRuns.reduce((a, x) => a + runDur(x), 0) / allRuns.length) : 0;
    const envApps = state.envList.filter((e) => envUrls(state.envs[e.id]).length);
    const envUp = envApps.filter((e) => envUrls(state.envs[e.id]).every((u) => (up.get(u.url) || {}).up));
    const firstDown = envApps.find((e) => !envUp.includes(e));
    const lastRun = allRuns.reduce((a, x) => (!a || (x.started || 0) > (a.started || 0) ? x : a), null);
    const runAll = async () => {
      for (const r of projectsOk) {
        runTrigger = 'all';
        await openProject(r.id, true);
        runTrigger = 'manual';
        for (let i = 0; i < 2400; i++) { // up to 20 minutes per project
          await new Promise((res) => setTimeout(res, 500));
          if (!(await api('GET', '/api/robot/runs')).some((x) => x.status === 'running')) break;
        }
      }
      showDashboard();
    };
    // ---- recent runs: repeats of the same project and result grouped, filtered by result ----
    const recent = rows.flatMap((r) => finished(r).map((x) => ({ ...x, pid: r.id, project: r.name }))).sort((a, b) => (b.started || 0) - (a.started || 0));
    const groups = [];
    for (const x of recent) {
      const g = groups[groups.length - 1];
      if (g && g.pid === x.pid && g.status === x.status && (g.failed || 0) === (x.failed || 0) && g.env === x.env && g.trigger === x.trigger && g.branch === x.branch) g.runs.push(x);
      else groups.push({ pid: x.pid, project: x.project, status: x.status, failed: x.failed, env: x.env, trigger: x.trigger, branch: x.branch, runs: [x] });
    }
    const recentBody = h('tbody');
    const drawRecent = (which) => {
      remember('recentFilter', which);
      const keep = groups.filter((g) => which === 'all' || (which === 'passed' ? g.status === 'passed' : g.status !== 'passed')).slice(0, 8);
      recentBody.replaceChildren(...(keep.length ? keep.map((g) => {
        const x = g.runs[0], durs = g.runs.map(runDur), lo = Math.min(...durs), hi = Math.max(...durs);
        return h('tr', null,
          h('td', { class: 'clip', title: g.runs.length > 1 ? `${g.project} × ${g.runs.length}` : g.project }, g.project, g.runs.length > 1 ? h('span', { class: 'hint' }, ` × ${g.runs.length}`) : null),
          h('td', { class: 'tight' }, resultPill(x)),
          h('td', { class: 'tight wide' }, `${x.passed || 0} passed, ${x.failed || 0} failed${x.skipped ? `, ${x.skipped} skipped` : ''}${x.http ? ` · ${plural(x.http, 'API call')}` : ''}`),
          h('td', { class: 'tight wide' }, TRIGGER_NAMES[x.trigger] || (x.kind === 'collection' ? 'Collection run' : 'Manual')),
          h('td', { class: 'tight wide' }, x.branch ? x.branch : ui.hint('–')),
          h('td', { class: 'tight wide' }, x.env || '–'),
          h('td', { class: 'num' }, lo === hi ? fmtMs(lo) : `${fmtMs(lo)}–${fmtMs(hi)}`),
          h('td', { class: 'num wide' }, ago(x.started)),
          h('td', { class: 'tight' }, ui.button({ label: 'Show', size: 'small', onClick: open(x.pid, () => follow(x.id, true)) })));
      }) : [h('tr', null, h('td', { colspan: '9' }, ui.hint(which === 'failed' ? 'No failed runs.' : 'No runs.')))]));
    };
    drawRecent(saved.recentFilter || 'all');
    dash.replaceChildren(...[
      ui.pageHead({
        title: 'Automation',
        sub: [plural(rows.length, 'Robot project'), paired.size ? plural(paired.size, 'paired collection') : null, lastRun ? `last run ${ago(lastRun.started)}` : null].filter(Boolean).join(' · '),
        actions: [
          ui.button({ label: 'Link a folder…', onClick: () => { linkForm.hidden = false; linkIn.focus(); } }),
          ui.button({ label: 'Import a zip…', onClick: () => zipIn.click() }),
          projectsOk.length > 1 && !anyRunning ? ui.button({ label: 'Run all projects', icon: 'play', onClick: () => runAll().catch((e) => toast(e.message, 'err')) }) : null,
          ui.iconButton('refresh', 'Refresh', () => renderDashboard().catch((e) => toast(e.message, 'err')))],
      }),
      linkForm, zipIn,
      rows.length ? ui.stats(
        ui.stat({ label: 'Failing now', value: failing.length, tone: failing.length ? 'err' : allRuns.length ? 'ok' : '', sub: failing.length ? failing.map((r) => r.name).join(', ') : allRuns.length ? "Every project's last run passed" : 'Nothing has run yet' }),
        ui.stat({ label: 'Flaky', value: flaky.length, tone: flaky.length ? 'warn' : '', sub: 'Changed result in the last 10 runs' }),
        ui.stat({ label: 'Pass rate, last 7 days', value: weekRuns.length ? `${Math.round(weekRate * 100)}%` : '–', tone: weekRuns.length ? rateTone(weekRate) : '', sub: weekRuns.length ? `${weekPassed} of ${plural(weekRuns.length, 'run')}` : 'No runs this week' }),
        ui.stat({ label: 'Average run', value: allRuns.length ? fmtMs(avgAll) : '–', sub: `${plural(tests, 'test')} in ${plural(rows.length, 'project')}` }),
        envApps.length
          ? ui.stat({ label: 'Apps answering', value: [String(envUp.length), h('small', null, ` of ${envApps.length}`)], sub: firstDown ? `${firstDown.name} is down` : "Every environment's app answers", subTone: firstDown ? 'err' : '' })
          : ui.stat({ label: 'Apps running', value: appRows.length, sub: 'On development ports' })) : null,
      rows.length ? ui.panelsEven(
        ui.panel({ title: 'Needs attention', sub: String(attention.length), flush: true,
          body: attention.length ? attention : ui.panelRow({ tag: 'All good', tone: 'ok', title: 'Nothing needs attention', text: 'No failing or flaky project, every app answers, every collection is paired.' }) }),
        allRuns.length ? (() => {
          const timeline = rows.flatMap((r) => finished(r).map((x) => ({ ...x, project: r.name }))).sort((a, b) => (a.started || 0) - (b.started || 0)).slice(-40);
          return ui.panel({ title: 'Pass rate per run', sub: `last ${plural(timeline.length, 'run')}, every project`,
            trailing: [h('span', { class: 'hint' }, ui.dot({ tone: 'err', label: 'Failed run' }), ' Failed run'), h('span', { class: 'hint' }, ui.dot({ tone: 'live', label: 'Latest' }), ' Latest')],
            body: ui.area(timeline.map((x, i) => ({ value: shareOf(x), tone: x.status !== 'passed' && x.status !== 'stopped' ? 'err' : i === timeline.length - 1 ? 'live' : '', title: `${x.project}, ${fmtWhen(x.started)}: ${x.passed || 0} passed, ${x.failed || 0} failed, ${fmtMs(runDur(x))}` })),
              { tone: 'live', fill: false, label: 'Pass rate per run', xLabels: [fmtWhen(timeline[0].started), fmtWhen(timeline[timeline.length - 1].started)] }) });
        })() : ui.panel({ title: 'Pass rate per run', body: ui.empty('Run a project: each run adds a point here.') })) : null,
      rows.length ? ui.panel({ title: 'Projects', sub: 'pass rate of the last 20 runs', flush: true,
        body: h('table', { class: 'grid' }, h('thead', null, h('tr', null, h('th', null, 'Project'), h('th', null, 'Last run'), h('th', { class: 'tight wide' }, 'Pass rate'),
          h('th', { class: 'num wide' }, 'Avg time'), h('th', { class: 'tight wide' }, 'Environment'), h('th', { class: 'tight wide' }, 'Paired collection'), h('th', { class: 'tight' }, ''))),
        h('tbody', null, ...rows.map(projectRow))) }) : null,
      allRuns.length ? ui.panel({ title: 'Recent runs', sub: 'repeated runs are grouped', flush: true,
        trailing: ui.seg([['all', 'All'], ['passed', 'Passed'], ['failed', 'Failed']], saved.recentFilter || 'all', drawRecent, { label: 'Show runs' }),
        body: h('table', { class: 'grid' }, h('thead', null, h('tr', null, h('th', null, 'Project'), h('th', { class: 'tight' }, 'Result'), h('th', { class: 'tight wide' }, 'Tests'),
          h('th', { class: 'tight wide' }, 'Trigger'), h('th', { class: 'tight wide' }, 'Branch'), h('th', { class: 'tight wide' }, 'Environment'), h('th', { class: 'num' }, 'Time'), h('th', { class: 'num wide' }, 'When'), h('th', { class: 'tight' }, ''))), recentBody) }) : null,
      rows.length ? null : ui.emptyPane({
        icon: 'folder', title: 'No Robot Framework project yet',
        text: 'Link a project folder from anywhere on this computer, import a zip, or put a project in your data folder. ApiMan finds its suites, tests, tags, test data and the environment keys it needs.',
        actions: [ui.button({ label: 'Link a folder…', size: 'small', onClick: () => { linkForm.hidden = false; linkIn.focus(); } }), ui.button({ label: 'Import a zip…', size: 'small', onClick: () => zipIn.click() })],
      }),
      ui.panelsEven(
        ui.panel({ title: 'Apps running on this computer', sub: 'common development ports', flush: true,
          body: appRows.length ? h('table', { class: 'grid' }, h('tbody', null, ...appRows.map((a) => {
            const base = a.url.replace(/\/$/, '');
            const using = state.envList.filter((e) => envUrls(state.envs[e.id]).some((u) => appKey(u.url) === appKey(base)));
            return h('tr', null, h('td', { class: 'mono clip', title: a.title ? `${base}: ${a.title}` : base }, ui.dot({ tone: 'ok', label: 'Answering' }), ' ', base),
              h('td', { class: 'num' }, ui.status(a.status, { small: true })), h('td', { class: 'tight wide' }, using.map((e) => e.name).join(', ') || '–'),
              h('td', { class: 'tight' }, ui.iconButton('plus', `Create an environment for ${base}`, () => envForApp(base, a.title).catch((e) => toast(e.message, 'err')), { size: 'small' })));
          }))) : ui.panelRow({ title: 'Nothing answering', text: 'Nothing on the usual development ports (3000, 4200, 5173, 8000, 8080…). Start your app and refresh.' }) }),
        allUrls.length ? ui.panel({ title: 'Environments', sub: "is each one's app answering?", flush: true,
          body: h('table', { class: 'grid' }, h('tbody', null, ...envApps.map((e) => h('tr', null,
            h('td', null, e.name),
            h('td', { class: 'mono clip' }, ...envUrls(state.envs[e.id]).map((u) => { const c = up.get(u.url); return h('div', { class: 'one-line', title: c && !c.up ? `${u.url}: ${c.error}` : u.url }, ui.dot({ tone: c && c.up ? 'ok' : 'err', label: c && c.up ? 'Answering' : 'Not answering' }), ` ${u.key} = ${u.url}`); })),
            h('td', { class: 'tight' }, ui.button({ label: 'Edit', size: 'small', onClick: () => aside(() => editEnvironment(e.id)) })))))) }) : null),
    ].filter(Boolean));
  }
  /** The project's test data is read in the background on load; a Run from a card waits for it. */
  async function loadSuiteDataNow() {
    if (suite && suite.loading) await suite.loading; // the load project open started
  }

  /** One click: an environment whose BASE_URL is a running app. */
  async function envForApp(base, title) {
    const same = state.envList.find((e) => envUrls(state.envs[e.id]).some((u) => appKey(u.url) === appKey(base)));
    if (same) { toast(`${same.name} already points at ${base}: use it (one environment per app).`, 'muted'); return; }
    const name = `${title ? `${title} ` : ''}${base.replace(/^https?:\/\//, '')}`.slice(0, 60);
    await backend.environments.create({ name, values: [{ key: 'BASE_URL', value: base, type: 'default', enabled: true }], _postman_variable_scope: 'environment' });
    await refreshEnvironments();
    renderEnvPicker();
    toast(`Created the "${name}" environment (BASE_URL = ${base}): pick it on a project.`, 'ok');
    await renderDashboard();
  }

  // =========================== Collection: the project's APIs from a Postman collection, run with its test data ===========================
  saved.pairs = saved.pairs || {}; // project id -> collection id ('' = none on purpose); absent: matched automatically
  const suitePane = h('div');
  let suite = null;     // { pair, datasets, unread, read } for the open project
  let starting = false; // a run is being started: a second click waits
  /** The project's test data: every CSV/TSV/JSON file in it (not its variable files), parsed once per project load. */
  async function loadSuiteData() {
    const files = project.data.filter((f) => /\.(csv|tsv|json)$/i.test(f.path) && !project.varfiles.includes(f.path)).slice(0, 80);
    const unread = project.data.filter((f) => /\.(ya?ml|xlsx?|xml|txt)$/i.test(f.path) && !project.varfiles.includes(f.path)).map((f) => f.path);
    const parsed = await Promise.all(files.map((f) => api('GET', `/api/robot/projects/${encodeURIComponent(project.id)}/file?path=${encodeURIComponent(f.path)}`)
      .then((r) => datasetsFrom(f.path, r.text)).catch(() => [])));
    return { datasets: parsed.flat(), unread, read: files.length, skippedFiles: Math.max(0, project.data.filter((f) => /\.(csv|tsv|json)$/i.test(f.path)).length - files.length) };
  }
  const suiteEnvId = () => (envSel.value && !envSel.value.startsWith('file:') ? envSel.value : '');
  function renderSuite() {
    if (!project || !suite) return;
    const pair = suite.pair;
    const overridden = Object.hasOwn(saved.pairs, project.id);
    const pairSel = ui.select([['__auto', 'Match automatically'], ['', 'Not paired'], ...state.colList.map((c) => [c.id, c.name])], {
      value: overridden ? saved.pairs[project.id] || '' : '__auto',
      onChange: () => {
        if (pairSel.value === '__auto') delete saved.pairs[project.id]; else saved.pairs[project.id] = pairSel.value;
        remember('pairs', saved.pairs);
        suite.pair = pairFor(project, saved.pairs);
        renderSuite();
      },
    });
    const head = h('div', { class: 'grid-3' }, ui.field('Postman collection', pairSel, { hint: pair ? (pair.auto ? 'Matched automatically: its requests are the API calls in these tests.' : 'Chosen by you.') : null }));
    if (!pair) {
      suitePane.replaceChildren(head, ui.hint(overridden && state.colList.length
        ? 'Not paired, on purpose. Pick the collection with this project\'s APIs to run its requests with this project\'s test data, as part of this suite.'
        : state.colList.length
        ? 'No collection shares a request with these tests. Pick the one with this project\'s APIs, and its requests run with this project\'s test data, as part of this suite.'
        : 'No Postman collection yet. Import one (Import, in the header) and it\'s matched with this project when its requests are the API calls in these tests.'));
      return;
    }
    const envId = suiteEnvId();
    const env = envId ? state.envs[envId] : null;
    const plan = planSuite(pair.cid, envId, suite.datasets, project.endpoints);
    const withData = plan.plan.filter((x) => x.source).length;
    // what only the environment can give: hosts, and values no test data fills
    const fromEnv = [...new Set(plan.plan.flatMap((x) => [...(x.hostMissing ? [x.hostVar] : []), ...x.missing]))];
    const keys = new Map(((env && env.values) || []).filter((v) => v.enabled !== false).map((v) => [normKey(v.key), v.key]));
    const renames = fromEnv.filter((k) => keys.has(normKey(k)) && keys.get(normKey(k)) !== k).map((k) => [keys.get(normKey(k)), k]);
    const absent = fromEnv.filter((k) => !keys.has(normKey(k)));
    const hostsMissing = [...new Set(plan.plan.filter((x) => x.hostMissing).map((x) => x.hostVar))];
    const shown = plan.plan.slice(0, 300);
    suitePane.replaceChildren(...[
      head,
      ui.meta([
        h('span', null, ui.value(String(plan.total)), ' requests'),
        h('span', null, ui.value(String(plan.covered)), ' also called by these tests'),
        h('span', null, ui.value(String(withData)), ' with test data'),
        h('span', null, ui.value(String(plan.cases)), plan.cases === 1 ? ' case to run' : ' cases to run'),
        h('span', null, ui.value(String(suite.read)), ' data files read'),
      ]),
      suite.unread.length ? ui.hint(`Not read (only CSV, TSV and JSON test data are): ${suite.unread.slice(0, 6).join(', ')}${suite.unread.length > 6 ? `, and ${suite.unread.length - 6} more` : ''}.`) : null,
      plan.capped ? ui.note(`Over ${MAX_CASES.toLocaleString()} cases: the requests past that limit are skipped. Split the test data, or pair a smaller collection.`, 'warn') : null,
      !env ? ui.note(`Pick an environment above: the collection's requests need ${fromEnv.slice(0, 4).map((k) => `{{${k}}}`).join(', ') || 'one for their host'}.`, 'warn') : null,
      env && hostsMissing.length ? ui.note(`${env.name} has no ${hostsMissing.map((k) => `{{${k}}}`).join(', ')}: the requests that use it can't run until it does.`, 'err') : null,
      env && renames.length ? ui.note(`One key for both: the collection needs ${renames.map(([, to]) => `{{${to}}}`).join(', ')}, and ${env.name} has ${renames.map(([from]) => from).join(', ')}. Robot reads either spelling, the collection needs the exact one.`, 'warn') : null,
      env && (renames.length || absent.length) ? ui.actions(...[
        renames.length ? ui.button({ label: `Rename to ${renames.map(([, to]) => to).join(', ')}`, size: 'small', onClick: () => renameKeys(env, renames).catch((e) => toast(e.message, 'err')) }) : null,
        absent.length ? ui.button({ label: `Add ${absent.length} missing to ${env.name}`, size: 'small', onClick: () => addKeys(env, absent.map((name) => ({ name }))).catch((e) => toast(e.message, 'err')) }) : null,
      ].filter(Boolean)) : null,
      ui.sectionHead('Requests and their test data', plan.plan.length > shown.length ? `the first ${shown.length} of ${plan.plan.length}` : null, null),
      h('table', { class: 'grid boxed' }, h('thead', null, h('tr', null, h('th', null, 'Request'), h('th', null, 'Test data'), h('th', { class: 'num' }, 'Cases'), h('th', null, 'Missing'), h('th', { class: 'tight' }, 'In tests'))),
        h('tbody', null, ...shown.map((x) => h('tr', null,
          h('td', null, ui.method(x.ed.method), ' ', x.ed.name, x.folder ? h('div', { class: 'hint' }, x.folder) : null),
          h('td', null, x.source ? [x.source, h('div', { class: 'hint' }, [x.why,
            x.fills.length || x.binds.length ? `fills ${[...x.fills.map((k) => `{{${k}}}`), ...x.binds.map(([, f]) => `${f.kind} ${f.key}`)].join(', ')}` : 'fills nothing in this request',
            x.unused.length ? `unused: ${x.unused.slice(0, 5).join(', ')}` : '', x.bodyNote, x.truncated ? `first ${MAX_ROWS_PER_REQUEST} rows (${x.truncated} more not run)` : ''].filter(Boolean).join('; '))] : ui.hint(x.need.length ? 'none found' : 'needs none')),
          h('td', { class: 'num' }, x.cases.length ? String(x.cases.length) : x.skipReason ? ui.hint(`skipped: ${x.skipReason}`) : '–'),
          h('td', null, x.hostMissing ? ui.pill(`{{${x.hostVar}}}`, 'err') : x.missing.length ? x.missing.slice(0, 4).map((k) => ui.pill(`{{${k}}}`, 'warn')) : '–'),
          h('td', { class: 'tight' }, x.covered ? ui.pill('Yes', 'ok') : '–'))))),
      ui.actions(ui.button({ label: 'Run collection with test data', size: 'small', onClick: () => runSuite().catch((e) => toast(e.message, 'err')) })),
    ].filter(Boolean));
  }
  /** One key that serves both: rename BASE_URL to baseUrl (Robot reads either spelling; a collection needs the exact one). */
  async function renameKeys(env, renames) {
    // a key another collection still uses by its old spelling is copied, not renamed, so that collection keeps working
    const usedElsewhere = (from) => state.colList.some((c) => suite && c.id !== suite.pair.cid && collectionVars(c.id).includes(from));
    const copied = [];
    await mutateDoc('environments', suiteEnvId(), (doc) => {
      for (const [from, to] of renames) {
        if (doc.values.some((v) => v.key === to)) continue;
        const v = doc.values.find((x) => x.key === from);
        if (!v) continue;
        if (usedElsewhere(from)) { doc.values.push({ ...v, key: to }); copied.push(from); } else v.key = to;
      }
      return true;
    });
    toast(copied.length ? `Added ${renames.map(([, to]) => to).join(', ')} to ${env.name} (${copied.join(', ')} kept: another collection uses it).`
      : `Renamed in ${env.name}: one key now serves the collection and the Robot tests.`, 'ok');
    renderKeys();
    renderSuite();
  }
  /** Run the paired collection with the project's test data; it's recorded as a run of this suite. */
  async function runSuite() {
    if (suiteCtrl || starting) { toast('A run is starting or going: wait for it or stop it first.', 'warn'); return; } // a double click starts one run
    starting = true;
    try { await runSuiteNow(); } finally { starting = false; }
  }
  async function runSuiteNow() {
    await loading;
    if (run && run.meta && run.meta.status === 'running') { toast(`${run.meta.projectName} is still running: wait for it or stop it first.`, 'warn'); return; }
    if (!suite || !suite.pair) throw new Error('Pair a Postman collection with this project first (Collection tab).');
    const cid = suite.pair.cid;
    const col = await withCol(cid);
    const envId = suiteEnvId();
    const plan = planSuite(cid, envId, suite.datasets, project.endpoints);
    const runnable = plan.plan.filter((x) => x.cases.length && !x.hostMissing);
    if (!runnable.length) throw new Error(plan.plan.some((x) => x.hostMissing) ? `Nothing can run: the environment has no {{${plan.plan.find((x) => x.hostMissing).hostVar}}}.` : 'This collection has no requests to run.');
    let meta;
    try {
      meta = await api('POST', '/api/robot/runs/collection', { project: project.id, projectName: project.name, collection: cid, collectionName: col.info.name,
        env: envId ? state.envs[envId].name : '', cases: plan.cases });
    } catch (e) { if (!(await showGoing(e))) throw e; return; }
    let buf = [], posting = Promise.resolve(), failedPost = null, lastPost = Date.now();
    const flush = (done) => {
      const events = buf; buf = []; lastPost = Date.now();
      posting = posting.then(() => api('POST', `/api/robot/runs/${encodeURIComponent(meta.id)}/events`, { events, ...(done ? { done } : {}) })).catch((e) => { failedPost = e; });
      return posting;
    };
    const suiteName = (parents) => [col.info.name, ...parents.map((x) => x.name)].join(' › ');
    buf.push({ t: 'suite_start', name: col.info.name, longname: col.info.name, tests: plan.cases + plan.plan.filter((y) => y.hostMissing || !y.cases.length).length });
    // the requests that can't run are results too: the suite says why
    for (const x of plan.plan.filter((y) => y.hostMissing || !y.cases.length)) {
      const name = x.ed.name;
      buf.push({ t: 'test_start', name, suite: [col.info.name, x.folder].filter(Boolean).join(' › '), tags: ['api'] },
        { t: 'test_end', name, suite: [col.info.name, x.folder].filter(Boolean).join(' › '), tags: ['api'],
          status: x.hostMissing ? 'FAIL' : 'SKIP', message: x.hostMissing ? `Not sent: the environment has no {{${x.hostVar}}}.` : x.skipReason ? `Skipped: ${x.skipReason}.` : `Skipped: over the ${MAX_CASES.toLocaleString()}-case limit.`, ms: 0 });
    }
    const byId = new Map(plan.plan.map((x) => [x.item.id, x]));
    suiteCtrl = new AbortController();
    // events as they come; and while one request takes long, a heartbeat so the run isn't taken for an abandoned one
    const timer = setInterval(() => { if (buf.length || Date.now() - lastPost > 20000) flush(); }, 400);
    $$('[role="tab"]', tabBar)[0].click();
    projHead.scrollIntoView({ block: 'start', behavior: 'smooth' });
    follow(meta.id).catch(() => {});
    try {
      await runCollection({
        cid, envId, signal: suiteCtrl.signal,
        only: (item) => { const x = byId.get(item.id); return !!x && x.cases.length > 0 && !x.hostMissing; },
        casesFor: (item) => byId.get(item.id).cases,
        onResult: ({ ed, parents, out, testCase }) => {
          if (failedPost) throw failedPost;
          if (suiteCtrl && suiteCtrl.signal.aborted) return; // cut off by Stop: not a result
          const name = ed.name + (testCase.label ? ` · ${testCase.label}` : '');
          const v = caseVerdict(out, testCase);
          const ms = out.res && !out.error ? out.res.timeMs : 0;
          const wire = out.wire || {};
          buf.push({ t: 'test_start', name, suite: suiteName(parents), tags: ['api'] });
          buf.push({ t: 'http', method: wire.method || ed.method, url: wire.url || ed.url, test: name, reqHeaders: headerObj(wire.headers),
            reqBody: wire.body && wire.body.kind === 'text' ? String(wire.body.text || '').slice(0, 65536) : '',
            ...(out.error ? { error: out.error, ms } : { status: out.res.status, reason: out.res.reason || '', ms, resHeaders: headerObj(out.res.headers),
              resBody: out.res.binary ? '(binary)' : String(out.res.body ?? '').slice(0, 65536), size: out.res.size }) });
          for (const tst of out.tests) buf.push({ t: 'kw_end', name: testCase.expect != null ? `${tst.name} (not deciding: this row expects ${testCase.expect})` : tst.name, lib: 'pm.test',
            status: testCase.expect != null ? 'NOT RUN' : tst.passed === false ? 'FAIL' : 'PASS', ms: 0, depth: 2, test: name });
          buf.push({ t: 'test_end', name, suite: suiteName(parents), status: v.status, message: v.message, ms, tags: ['api'] });
        },
      });
      buf.push({ t: 'suite_end', name: col.info.name, longname: col.info.name, status: 'PASS' });
      await flush(suiteCtrl.signal.aborted ? 'stopped' : 'done');
    } catch (e) {
      buf.push({ t: 'log', level: 'ERROR', text: e.message });
      await flush(suiteCtrl && suiteCtrl.signal.aborted ? 'stopped' : 'error'); // cut short: failed, never "passed"
      throw e;
    } finally {
      clearInterval(timer);
      suiteCtrl = null;
    }
    if (failedPost) throw new Error(`Couldn't record the run: ${failedPost.message}`);
  }

  let loading = null; // the project being loaded: Run waits for it
  const noFailures = ui.hint('No failures in this run.');
  const [tabBar, ...panes] = ui.tabs([
    { key: 'live', label: 'Steps', content: live },
    { key: 'api', label: ['API calls', apiCount], content: apiPane },
    { key: 'fail', label: ['Failures', failCount], content: [noFailures, failures] },
    { key: 'reports', label: 'Reports', content: reportsPane },
    { key: 'compare', label: 'Last two runs', content: comparePane },
    { key: 'history', label: 'History', content: historyPane },
    { key: 'keys', label: 'Variables', content: keysPane },
    { key: 'data', label: 'Test data', content: [ui.field('Data for this run (JSON)', dataEd, { hint: 'Each key becomes a ${variable} for the run, over the environment\'s value. Saved with the run.' }), filesPane, fileView] },
    { key: 'collection', label: 'Collection', content: suitePane },
  ], (k) => {
    activeTab = k; liveFor();
    if (k === 'history') renderHistory().catch((e) => toast(e.message, 'err'));
    if (k === 'reports') renderReports().catch((e) => toast(e.message, 'err'));
    if (k === 'compare') renderCompare().catch((e) => toast(e.message, 'err'));
  }, { cls: 'run-tabs', underline: true });
  const tabsRow = h('div', { class: 'run-tabs-row' }, tabBar);
  stepsCard.append(tabsRow, ...panes);
  new ResizeObserver(() => fitTabs(tabBar)).observe(tabsRow);
  const pythonNote = h('div');

  function loadProject() { loading = loadProjectNow(); return loading; }
  async function loadProjectNow() {
    project = await api('GET', `/api/robot/projects/${encodeURIComponent(projSel.value)}`);
    drawHead(run && run.meta && run.meta.project === project.id ? run.meta : null);
    const tests = project.suites.reduce((a, s) => a + s.tests.length, 0);
    targetSel.replaceChildren(...ui.select([['', `Everything (${tests} tests)`], ...project.suites.map((s) => ({ group: s.path, options: [
      [s.path, `All of ${s.name} (${s.tests.length})`], ...s.tests.map((t) => [`${s.path}::${t.name}`, `${t.name}${t.tags.length ? `  [${t.tags.join(', ')}]` : ''}`])] }))], { value: saved.target || '' }).childNodes);
    targetSel.value = [...targetSel.options].some((o) => o.value === saved.target) ? saved.target : '';
    const tags = [...new Set(project.suites.flatMap((x) => x.tests.flatMap((t) => t.tags)))].sort((x, y) => x.localeCompare(y)).slice(0, 12);
    // this project's own remembered tags, and only ones it still has (another project's matched nothing: Robot exit 252)
    tagsIn.value = String((saved.includes || {})[project.id] || '').split(',').map((x) => x.trim()).filter((x) => x && tags.includes(x)).join(', ');
    const toggleTag = (tg) => {
      const cur = tagsIn.value.split(',').map((x) => x.trim()).filter(Boolean);
      tagsIn.value = (cur.includes(tg) ? cur.filter((x) => x !== tg) : [...cur, tg]).join(', ');
      rememberTags();
      drawChips();
    };
    tagMenu = { tags, toggle: toggleTag };
    const drawChips = () => {
      const on = tagsIn.value.split(',').map((x) => x.trim());
      tagChips.replaceChildren(...tags.map((tg) => ui.button({ label: tg, variant: 'ghost', size: 'small', pressed: on.includes(tg), title: `Only tests tagged ${tg} (click again to remove)`, onClick: () => toggleTag(tg) })));
    };
    drawChips();
    pythonNote.replaceChildren(project.python.error ? ui.note(project.python.error, 'err') : '');
    pythonNote.hidden = !project.python.error;
    await Promise.all(state.colList.map((c) => withCol(c.id).catch(() => null)));
    suite = { pair: pairFor(project, saved.pairs), datasets: [], unread: [], read: 0 };
    fillEnvs();
    envSel.value = saved.envs[project.id] ?? '';
    // first time: the environment with most of what both the tests and the paired collection need (never a second one)
    if (saved.envs[project.id] == null) envSel.value = bestEnv([...project.keys.map((k) => k.name), ...(suite.pair ? collectionVars(suite.pair.cid) : [])], { hosts: suite.pair ? collectionHosts(suite.pair.cid) : null }) || '';
    drawEnvDot();
    renderKeys();
    renderFiles();
    fileView.replaceChildren();
    suitePane.replaceChildren(ui.emptyPane({ title: 'Reading the test data…' }));
    const mine = suite; // a slower load for a project you've left must not land on this one
    mine.loading = loadSuiteData().then((d) => { if (suite === mine) { Object.assign(mine, d); renderSuite(); } }).catch((e) => { if (suite === mine) suitePane.replaceChildren(ui.note(e.message, 'err')); });
  }

  // ---- running and following a run ----
  const resetLive = () => {
    http = []; httpBody.replaceChildren(); httpDetail.replaceChildren(); apiPane[1].hidden = true; httpEmpty.hidden = false; apiCount.textContent = '0'; failCount.textContent = '0'; requestAnimationFrame(() => fitTabs(tabBar));
    usesBrowser = false; liveFor(); stepsEmpty.hidden = false;
    steps.replaceChildren(); latestBody.replaceChildren(); latest.hidden = true; openSteps.clear(); groupOf.clear();
    failures.hidden = true; noFailures.hidden = false; failures.replaceChildren(); shotImg.hidden = true; shotEmpty.hidden = false; shotCaption.textContent = 'Waiting for a page'; browserUrl.textContent = 'about:blank';
    if (shotUrl) URL.revokeObjectURL(shotUrl), (shotUrl = null);
    bar.replaceChildren(ui.splitBar([]));
  };
  const counts = { tests: 0, done: 0, pass: 0, fail: 0, skip: 0 };
  const openSteps = new Map(); // "test id:depth" -> the running step's row, replaced when it ends
  const groupOf = new Map();   // test id -> its heading row
  const addRow = (row, replace = null) => {
    const atEnd = steps.scrollTop + steps.clientHeight >= steps.scrollHeight - 24;
    stepsEmpty.hidden = true;
    if (replace && replace.isConnected) replace.replaceWith(row); else steps.append(row);
    while (steps.childElementCount > 1500) steps.firstChild.remove();
    if (atEnd) steps.scrollTop = steps.scrollHeight;
  };
  const MARK = { ok: 'ok', '': 'ok', err: 'err', warn: 'warn', muted: 'todo' };
  /** A plain line in the steps (ApiMan's own notes, Robot's output): a step with a mark in its tone. */
  const line = (src, text, tone = '') => addRow(ui.tlStep({ mark: MARK[tone] || 'todo', text, time: src, tone: tone === 'err' ? 'err' : tone === 'muted' ? 'muted' : '' }));
  const kwText = (e) => `${e.lib ? `${e.lib}.` : ''}${e.name}${e.args && e.args.length ? `  ${e.args.join('  ')}` : ''}`;
  let latestShot = null, shotSeq = 0, lastHttpError = '';
  function apply(e) {
    if (e.t === 'suite_start' && !counts.tests) counts.tests = e.tests || 0;
    else if (e.t === 'suite_start') { /* suites show in each test's heading */ }
    else if (e.t === 'test_start') { const g = ui.tlGroup(e.name, 'running', 'now'); groupOf.set(e.tid, g); addRow(g); }
    else if (e.t === 'kw_start' && e.depth <= 3 && e.kind !== 'SETUP') {
      const row = ui.tlStep({ mark: 'now', text: kwText(e), tone: e.depth > 1 ? 'muted' : '' });
      openSteps.set(`${e.tid}:${e.depth}`, row);
      addRow(row);
    } else if (e.t === 'kw_end' && e.depth <= 3 && e.kind !== 'SETUP' || e.t === 'kw_end' && e.status === 'FAIL' && e.depth <= 3) {
      const key = `${e.tid}:${e.depth}`, was = openSteps.get(key);
      openSteps.delete(key);
      const text = was ? was.querySelector('.tl-text').firstChild.textContent : kwText(e);
      addRow(ui.tlStep({ mark: e.status === 'FAIL' ? 'err' : e.status === 'PASS' ? 'ok' : 'todo', text, time: e.ms ? fmtMs(e.ms) : '', tone: e.status === 'FAIL' ? 'err' : e.depth > 1 || e.status !== 'PASS' ? 'muted' : '' }), was);
    } else if (e.t === 'test_end') {
      const g = groupOf.get(e.tid);
      if (g) { const word = { PASS: 'passed', FAIL: 'failed', SKIP: 'skipped' }[e.status] || String(e.status).toLowerCase(); g.replaceWith(ui.tlGroup(e.name, `${word}${e.ms ? ` ${fmtMs(e.ms)}` : ''}`, runTone(e.status))); groupOf.delete(e.tid); }
      counts.done++; if (e.status === 'PASS') counts.pass++; else if (e.status === 'FAIL') counts.fail++; else counts.skip++;
      // 43: an HTTP error already shown above isn't repeated
      if (e.status === 'FAIL' && e.message && e.message !== lastHttpError) line('', e.message, 'err');
      if (e.status === 'FAIL' && run) addFailure(e, run.id);
    } else if (e.t === 'log' && e.level !== 'FAIL') line(e.level, e.text, e.level === 'WARN' ? 'warn' : 'err');
    else if (e.t === 'http') {
      lastHttpError = e.error || ''; addHttp(e);
      addRow(ui.tlStep({ mark: e.error || e.status >= 500 ? 'err' : e.status >= 400 ? 'warn' : 'ok', text: `${e.method} ${e.url}${e.error ? `: ${e.error}` : ''}`, time: e.error ? 'error' : String(e.status), tone: e.error ? 'err' : 'muted' }));
    }
    if (e.shot) latestShot = { name: e.shot, step: e.name };
    if (e.shot || e.lib === 'Browser') usesBrowser = true;
    if (e.t === 'kw_start' && /^(go to|new page)$/i.test(e.name || '') && e.args && e.args[0]) browserUrl.textContent = e.args[0];
  }
  const projHead = h('div');
  const runBtn = ui.button({ label: 'Run tests', icon: 'play', onClick: () => start().catch((e) => toast(e.message, 'err')) });
  const logBtn = ui.button({ label: 'Robot log', variant: 'ghost', onClick: () => {
    if (!run) return;
    const t = $$('[role="tab"]', tabBar).find((b) => b.textContent.trim().startsWith('History'));
    if (t) t.click();
    showRobotPage(run.id, 'log.html');
  } });
  /** The project's heading: back to the dashboard, its name, the run's state and time. */
  const drawHead = (meta = null) => {
    const running = meta && meta.status === 'running';
    const total = meta ? counts.tests || (meta.passed || 0) + (meta.failed || 0) + (meta.skipped || 0) : 0;
    const elapsed = meta ? Math.round(((meta.ended || Date.now() / 1000) - meta.started) * 1000) : 0;
    const word = !meta ? null : running ? `Running${total ? ` · test ${Math.min(counts.done + 1, total)} of ${total}` : ''}` : meta.status === 'stopped' ? 'Stopped' : meta.status === 'failed' ? 'Failed' : 'Passed';
    projHead.replaceChildren(ui.pageHead({
      back: ui.button({ label: '‹ Automation', variant: 'ghost', size: 'small', onClick: showDashboard }),
      title: project ? project.name : 'Project',
      badges: meta ? [ui.pill(word, running ? 'live' : runTone(meta.status)), h('span', { class: 'hint mono' }, fmtMs(elapsed))] : [],
      sub: project ? [plural(project.suites.reduce((a, x) => a + x.tests.length, 0), 'test'), plural(project.suites.length, 'suite'),
        project.python && !project.python.error ? (project.python.version ? `Robot Framework ${project.python.version}` : 'Python checked when you run') : null,
        project.linked ? project.path : null].filter(Boolean).join(' · ') : '',
      actions: mountEl ? [meta && meta.kind !== 'collection' && !running ? logBtn : null, runBtn] : [],
    }));
  };
  function renderSummary(meta, console) {
    drawHead(meta);
    fitTabs(tabBar); // the counts on API calls and Failures change the tabs' width
    browserBadge.textContent = meta.status === 'running' ? 'Live' : 'Last screen';
    const running = meta.status === 'running';
    const total = counts.tests || (meta.passed || 0) + (meta.failed || 0) + (meta.skipped || 0);
    // as designed: passed, failed (and the test running now) side by side; the words above the bar
    const of = (n) => (total ? n / total : 0);
    const going = running && total && counts.done < total ? 1 : 0;
    bar.replaceChildren(ui.splitBar(total ? [['ok', of(counts.pass)], ['err', of(counts.fail)], ['muted', of(counts.skip)], ['live', of(going)]]
      : [[meta.status === 'stopped' ? 'warn' : running ? 'live' : 'ok', running ? 0.05 : 1]]));
    summary.textContent = [counts.pass ? `${counts.pass} passed` : null, counts.fail ? `${counts.fail} failed` : null, counts.skip ? `${counts.skip} skipped` : null,
      going ? '1 running' : null, !counts.done && !going ? (running ? 'starting' : 'nothing ran') : null].filter(Boolean).join(' · ');
    if (!running && !counts.done && meta.exitCode) line('Robot', (console || '').trim().split('\n').slice(-12).join('\n') || `Robot exited with code ${meta.exitCode}.`, 'err');
  }
  async function follow(runId, replay = false) {
    if (run && run.timer) clearTimeout(run.timer);
    resetLive();
    Object.assign(counts, { tests: 0, done: 0, pass: 0, fail: 0, skip: 0 });
    run = { id: runId, offset: 0, timer: null, meta: null };
    if (replay) $$('[role="tab"]', tabBar)[0].click();
    const tick = async () => {
      if (!run || run.id !== runId || !alive()) return;
      let res;
      try { res = await api('GET', `/api/robot/runs/${encodeURIComponent(runId)}?from=${run.offset}`); } catch (e) {
        if (!run.failedOnce) toast(`Lost track of the run for a moment: ${e.message}`, 'warn');
        run.failedOnce = true;
        run.timer = setTimeout(tick, 1000); // try again: the run goes on regardless
        return;
      }
      if (!run || run.id !== runId) return;
      latestShot = null;
      res.events.forEach(apply);
      run.offset = res.next; run.meta = res.meta;
      liveFor();
      if (latestShot) {
        const shot = latestShot, seq = ++shotSeq;
        runFile(runId, shot.name).then((url) => {
          if (!run || run.id !== runId || seq !== shotSeq) return URL.revokeObjectURL(url); // a newer screen is already up
          if (shotUrl) URL.revokeObjectURL(shotUrl);
          shotUrl = url; shotImg.src = url; shotImg.hidden = false; shotEmpty.hidden = true;
          shotCaption.textContent = `After: ${shot.step}`;
        }).catch(() => {});
      }
      renderSummary(res.meta, res.console);
      const running = res.meta.status === 'running';
      setRunButton(running);
      if (running || res.events.length) run.timer = setTimeout(tick, running ? 250 : 50);
      else if (!replay) {
        const st = res.meta.status;
        toast(st === 'passed' ? `All ${counts.pass} tests passed.` : st === 'stopped' ? 'Run stopped.'
          : counts.done ? `${counts.fail} of ${counts.done} tests failed.` : 'The run ended before any test ran: see Steps for why.', st === 'passed' ? 'ok' : st === 'stopped' ? 'muted' : 'err');
      }
    };
    await tick();
  }
  /** The footer's Run (Stop while a run goes); hidden on the dashboard, where each project has its own Run. */
  const setRunButton = (running) => {
    const b = $('#dlgFoot .btn.primary');
    if (b && !mountEl) { b.textContent = running ? 'Stop' : 'Run tests'; b.hidden = !dash.hidden; }
    runBtn.replaceChildren(...ui.button({ label: running ? 'Stop' : 'Run tests', icon: running ? 'stop' : 'play' }).childNodes);
    runBtn.classList.toggle('danger', running);
  };
  async function start() {
    if (suiteCtrl) { suiteCtrl.abort(); return; } // Stop: a collection run going here stops, whatever else is happening
    if (starting) return; // a double click starts one run
    starting = true;
    try { await startNow(); } finally { starting = false; }
  }
  async function startNow() {
    if (run && run.meta && run.meta.status === 'running' && run.meta.project !== project.id) {
      toast(`${run.meta.projectName} is still running: wait for it or stop it first.`, 'warn');
      return;
    }
    if (run && run.meta && run.meta.status === 'running' && run.meta.kind === 'collection') {
      if (suiteCtrl) { suiteCtrl.abort(); return; } // it runs here, in this page
      // started in a page that's gone (reloaded, closed): Stop marks it stopped, it never starts another run
      await api('POST', `/api/robot/runs/${encodeURIComponent(run.id)}/events`, { events: [], done: 'stopped' }).catch(() => {});
      run.meta.status = 'stopped';
      return;
    }
    if (run && run.meta && run.meta.status === 'running') {
      const { stopped } = await api('POST', `/api/robot/runs/${encodeURIComponent(run.id)}/stop`);
      if (stopped) return;
      run.meta.status = 'stopped'; // the server isn't running it any more: start a new run
    }
    await loading;
    if (!project || project.id !== projSel.value) { toast('Still opening that project: try again in a moment.', 'muted'); return; }
    let data = null;
    if (dataText.trim()) {
      try { data = JSON.parse(dataText); } catch (e) { throw new Error(`Test data isn't valid JSON: ${e.message}`); }
      if (data === null || typeof data !== 'object' || Array.isArray(data)) throw new Error('Test data must be a JSON object: each key becomes a ${variable}.');
    }
    const cut = targetSel.value.indexOf('::');
    const [suite, test] = cut < 0 ? [targetSel.value, ''] : [targetSel.value.slice(0, cut), targetSel.value.slice(cut + 2)];
    const file = envSel.value.startsWith('file:') ? envSel.value.slice(5) : '';
    let meta;
    try {
      meta = await api('POST', '/api/robot/runs', { project: project.id, suite: suite || '.', test: test || '', include: tagsIn.value, envId: file ? '' : envSel.value, varfile: file, data, speed: speedSel.value, trigger: runTrigger });
    } catch (e) { if (!(await showGoing(e))) throw e; return; }
    $$('[role="tab"]', tabBar)[0].click();
    projHead.scrollIntoView({ block: 'start', behavior: 'smooth' }); // the heading, options and live view fill the window
    await follow(meta.id);
  }

  // as designed: the run's options in one row (what, tags, environment, speed), its progress beside them; then the live
  // browser beside a card holding the steps and the other tabs
  projectView.append(
    projHead,
    h('div', { class: 'run-options' },
      h('div', { class: 'run-chips' },
        ui.chip('Run', targetSel),
        ui.chip('Tags', tagsIn, ui.iconButton('dots', 'Choose tags', (e) => {
          const on = tagsIn.value.split(',').map((x) => x.trim());
          showMenu(e.currentTarget, tagMenu.tags.length ? tagMenu.tags.map((tg) => ({ label: tg, current: on.includes(tg), onClick: () => tagMenu.toggle(tg) })) : [{ label: 'This project has no tags', onClick: () => {} }]);
        }, { size: 'small', 'aria-haspopup': 'menu' })),
        ui.chip(null, envSel, null, envDot),
        ui.chip('Speed', speedSel)),
      h('div', { class: 'run-progress' }, h('div', { class: 'run-progress-head' }, h('span', null, 'Progress'), summary), bar)),
    h('div', { class: 'run-python' }, pythonNote),
    liveGrid);
  if (mountEl) {
    mountEl.replaceChildren(h('div', { class: 'automation' }, dash, projectView));
    mounted.refresh = () => (dash.hidden ? Promise.resolve() : renderDashboard());
  } else openDialog({
    title: 'Automation', full: true, page: automationWin.only, tall: true,
    body: [dash, projectView],
    // Automation's own window: the whole window, nothing to close (the API client is in the other window).
    // Opened here only when the browser blocked that window: then it closes like any dialog.
    cancel: automationWin.only ? false : 'Close', closable: !automationWin.only,
    onClose: () => {
      if (run && run.timer) clearTimeout(run.timer); run = null; if (shotUrl) URL.revokeObjectURL(shotUrl); releaseHistory();
      if (automationWin.aside || automationWin.only) return;
      document.title = 'ApiMan';
      if (location.hash === '#automation') history.replaceState(null, '', location.pathname + location.search);
    },
    buttons: [{ label: 'Run tests', primary: true, onClick: () => { start().catch((e) => toast(e.message, 'err')); return false; } }],
  });
  setRunButton(false);
  if (!mountEl) document.title = 'Automation · ApiMan';
  // files changed on disk (a project added, tests edited): the dashboard shows it; an open project waits for Refresh
  document.addEventListener('apiman:datachanged', () => { if (alive() && !dash.hidden) renderDashboard().catch(() => {}); });
  // only Automation's own window carries the address: the pop-up fallback over the API client must not, or a reload locks it in
  if (!mountEl && automationWin.only && location.hash !== '#automation') history.replaceState(null, '', `${location.pathname}${location.search}#automation`);
  // a run still going (started before this window opened): show it; otherwise the dashboard
  const going = (await api('GET', '/api/robot/runs')).find((r) => r.status === 'running');
  if (going && projects.some((x) => x.id === going.project)) {
    try { await openProject(going.project); follow(going.id).catch(() => {}); return; } catch (e) { toast(e.message, 'err'); showDashboard(); return; }
  }
  await renderDashboard();
}
