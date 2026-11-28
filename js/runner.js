// The collection Runner and the headless run the CLI drives.
import { $, download, h } from './dom.js';
import { fmtMs, fmtSize } from './util.js';
import { toast, ui } from './ui.js';
import { scopesFor, state } from './state.js';
import { api } from './storage.js';
import { eachRequest, fromItem, isFolder, locate } from './model.js';
import { canMoveOrigin, execute, urlVariableNames } from './execute.js';
import { setActiveEnv } from './data.js';
import { cur } from './tabs.js';
import { labelWithFolder, renderSidebar, withCol } from './sidebar.js';
import { renderResolved } from './editor.js';
import { openDialog } from './dialog.js';
import {
  DATA_FILE_MAX, DATA_ROWS_MAX, STEP_MAX, dataSummary, normalizeDataRows, parseIterationData
} from './rundata.js';
import {
  REPORT_BODIES_BUDGET, REPORT_HTML_MAX, publicResult, reportWithin, runReportHtml, runReportJson,
  runReportJunit, runResultRecord
} from './report.js';
import { applyBind } from './suites.js';

/** The run as the reports describe it; results are added by the caller. */
function newRunRecord({ cid, folderId, iterations, dataFile = null }) {
  const col = state.cols[cid];
  const folder = folderId && col ? locate(col, folderId) : null;
  const env = state.activeEnv && state.envs[state.activeEnv];
  return {
    collection: col ? String(col.info && col.info.name || 'Collection') : 'Collection', folder: folder ? folder.item.name : null,
    environment: env ? env.name : '', dataFile, iterations, startedAt: new Date().toISOString(), results: [], stopped: false, error: '',
  };
}

// ---------- runner ----------
export async function openRunner(cid, folderId) {
  if (!state.colList.length) { toast('Create or import a collection first.', 'warn'); return; }
  await Promise.all(state.colList.map((c) => withCol(c.id).catch(() => {})));
  const colSel = ui.select(state.colList.map((c) => [c.id, labelWithFolder(c)]), { value: cid || (cur() && cur().cid) || state.colList[0].id });
  const folderSel = ui.select([]);
  const iterIn = ui.input({ type: 'number', num: true, min: '1', max: '1000', value: '1' });
  const delayIn = ui.input({ type: 'number', num: true, min: '0', max: '60000', value: '0' });
  const stopCheck = ui.check({ label: 'Stop on first failure' });
  const keepCheck = ui.check({ label: 'Save variable changes', help: 'Values set by scripts (like a login token) are saved to the environment and collection.' }); // opt-in: a run doesn't rewrite your files unless you ask
  const stopOnFail = stopCheck.input, keepVars = keepCheck.input;
  const fillFolders = () => {
    const col = state.cols[colSel.value];
    folderSel.replaceChildren(h('option', { value: '' }, 'Whole collection'));
    const walk = (items, depth) => { for (const it of items) if (isFolder(it)) { folderSel.append(h('option', { value: it.id, ...(it.id === folderId ? { selected: true } : {}) }, `${'– '.repeat(depth)}${it.name}`)); walk(it.item, depth + 1); } };
    if (col) walk(col.item, 0);
  };
  colSel.addEventListener('change', () => { folderId = null; fillFolders(); });
  fillFolders();

  // Data file: one iteration per row; its columns are {{variables}} and pm.iterationData
  let data = null; // { name, rows, columns, format }
  const DATA_NONE = 'None: every iteration uses the same values. A CSV or JSON file runs once per row.';
  const dataInfo = h('div', null, ui.hint(DATA_NONE));
  const dataPick = ui.input({ type: 'file', hidden: true, accept: '.csv,.json,text/csv,application/json', 'aria-label': 'Data file' });
  const dataBtn = ui.button({ label: 'Choose file', size: 'small', onClick: () => dataPick.click() });
  const dataClear = ui.button({ label: 'Remove', size: 'small', hidden: true, onClick: () => setData(null) });
  const setData = (d, err = null, name = '') => {
    data = d;
    dataBtn.textContent = d ? 'Change file' : 'Choose file';
    dataClear.hidden = !d && !err;
    iterIn.max = d ? String(d.rows.length) : '1000';
    iterIn.value = d ? String(d.rows.length) : '1';
    dataInfo.replaceChildren(err ? ui.note(`${name}: ${err}`, 'err') : d ? ui.hint(`${d.name} · ${dataSummary(d)}`, { title: d.name }) : ui.hint(DATA_NONE));
    if (!d) dataPick.value = '';
  };
  dataPick.addEventListener('change', async () => {
    const f = dataPick.files[0];
    if (!f) return;
    try {
      if (f.size > DATA_FILE_MAX) throw new Error(`The file is larger than ${fmtSize(DATA_FILE_MAX)}.`);
      setData({ name: f.name, ...parseIterationData(await f.text(), f.name) });
    } catch (e) { setData(null, e.message, f.name); }
  });
  const dataField = ui.field('Data file', h('div', { class: 'field-row' }, dataBtn, dataClear, dataPick));
  dataField.append(dataInfo);

  const summary = ui.meta([]);
  const bar = ui.progress();
  const tbody = h('tbody');
  const head = h('tr');
  let lastRun = null;
  const fmtSel = ui.select([['html', 'HTML report'], ['json', 'JSON'], ['junit', 'JUnit XML']], { size: 'small', 'aria-label': 'Report format' });
  const bodiesCheck = ui.check({ label: 'Include headers and bodies (secrets masked)' });
  fmtSel.addEventListener('change', () => { bodiesCheck.hidden = fmtSel.value === 'junit'; });
  const exportReport = () => {
    if (!lastRun) return;
    const bodies = bodiesCheck.input.checked;
    const base = String(lastRun.collection).replace(/[^\w.-]+/g, '-').replace(/^-+|-+$/g, '') || 'run';
    const [text, ext, type] = fmtSel.value === 'json' ? [runReportJson(lastRun, { bodies }), 'json', 'application/json']
      : fmtSel.value === 'junit' ? [runReportJunit(lastRun), 'xml', 'application/xml'] : [runReportHtml(lastRun, { bodies }), 'html', 'text/html'];
    download(`${base}-report.${ext}`, text, `${type};charset=utf-8`);
    toast(lastRun.bodiesCut && bodies ? 'Report exported. Later requests have no bodies: the run was too large to keep them all.' : 'Report exported', lastRun.bodiesCut && bodies ? 'warn' : 'ok');
  };
  const exportBar = ui.toolbar([fmtSel, bodiesCheck], [ui.button({ label: 'Export report', icon: 'download', variant: 'ghost', size: 'small', onClick: exportReport })], { hidden: true });
  const results = h('div', { id: 'runResults', hidden: true }, summary, bar, exportBar,
    h('table', { class: 'grid' }, h('thead', null, head), tbody));
  let ctrl = null;
  const runErr = h('div');
  /** Iterations: a whole number 1–1000; delay: a whole number of ms 0–60000. Run is off until both are. */
  const checkInputs = () => {
    const it = iterIn.value.trim(), dl = delayIn.value.trim();
    const bad = !/^\d+$/.test(it) || +it < 1 || +it > 1000 ? 'Iterations must be a whole number from 1 to 1000.'
      : dl !== '' && (!/^\d+$/.test(dl) || +dl > 60000) ? 'The delay must be a whole number of milliseconds from 0 to 60000.' : '';
    iterIn.setAttribute('aria-invalid', String(bad.startsWith('Iterations')));
    delayIn.setAttribute('aria-invalid', String(bad.startsWith('The delay')));
    runErr.replaceChildren(bad ? ui.note(bad, 'err') : '');
    const b = $('#dlgFoot .btn.primary');
    if (b && !ctrl) b.disabled = !!bad;
    return !bad;
  };
  iterIn.addEventListener('input', checkInputs);
  delayIn.addEventListener('input', checkInputs);

  openDialog({
    title: 'Collection runner',
    cancel: 'Close',
    body: [
      h('div', { class: 'grid-2' }, ui.field('Collection', colSel), ui.field('Folder', folderSel)),
      h('div', { class: 'grid-2' }, ui.field('Iterations', iterIn), ui.field('Delay between requests (ms)', delayIn)),
      runErr,
      dataField,
      keepCheck,
      stopCheck,
      results,
    ],
    onClose: () => { if (ctrl) ctrl.abort(); },
    // Not awaited, so the button stays clickable as "Stop" while the run is in progress.
    buttons: [{ label: 'Run', primary: true, onClick: () => {
      if (ctrl) { ctrl.abort(); return false; }
      if (!checkInputs()) return false;
      run().catch((e) => { toast(e.message, 'err'); ctrl = null; const b = $('#dlgFoot .btn.primary'); if (b) b.textContent = 'Run again'; });
      return false;
    } }],
  });

  async function run() {
    const runCid = colSel.value;
    const rows = data ? data.rows : null;
    const iterations = Math.max(1, Math.min(rows ? rows.length : 1000, Number(iterIn.value) || (rows ? rows.length : 1)));
    const runBtn = $('#dlgFoot .btn.primary');
    ctrl = new AbortController();
    runBtn.textContent = 'Stop';
    results.hidden = false;
    exportBar.hidden = true;
    tbody.replaceChildren();
    head.replaceChildren(h('th', { class: 'tight' }, '#'), ...(rows ? [h('th', { class: 'tight' }, 'Row')] : []), h('th', null, 'Request'),
      ...['Status', 'Time', 'Tests'].map((x) => h('th', { class: 'num' }, x)));
    const record = newRunRecord({ cid: runCid, folderId: folderSel.value || null, iterations, dataFile: data ? { name: data.name, rows: data.rows.length, columns: data.columns } : null });
    const budget = { left: REPORT_BODIES_BUDGET };
    const started = performance.now();
    let t = null;
    try {
      t = await runCollection({
        cid: runCid, folderId: folderSel.value || null, iterations, delay: Number(delayIn.value) || 0, iterationData: rows,
        stopOnFail: stopOnFail.checked, keepVars: keepVars.checked, signal: ctrl.signal,
        onResult: (r) => {
          const { it, step, dataRow, ed, out, tp, totals } = r;
          record.results.push(runResultRecord(r, budget));
          if (budget.left <= 0) record.bodiesCut = true;
          const { n, pass, fail, errors, skipped, totalMs, ok, c4, c5, total } = totals;
          tbody.append(h('tr', null,
            h('td', { class: 'tight' }, iterations > 1 ? `${it + 1}.${step + 1}` : String(n)),
            ...(rows ? [h('td', { class: 'tight' }, String(dataRow))] : []),
            h('td', null, ui.method(ed.method), ' ', ed.name,
              ...out.tests.filter((x) => x.passed === false).map((x) => ui.result('err', 'Fail', `${x.name}: ${x.error}`, null, { compact: true })),
              out.skipped ? ui.result('muted', 'Skipped', 'pm.execution.skipRequest() in a pre-request script', null, { compact: true }) : null,
              out.error ? ui.result('err', 'Error', out.error, null, { compact: true }) : null),
            h('td', { class: 'num' }, (out.error || out.skipped ? '–' : ui.status(out.res.status))),
            h('td', { class: 'num' }, out.res && !out.error ? fmtMs(out.res.timeMs) : '–'),
            h('td', { class: 'num' }, out.tests.length ? `${tp}/${out.tests.length}` : '–')));
          bar.firstChild.style.width = `${Math.min(100, (n / total) * 100)}%`;
          bar.classList.toggle('err', fail + errors + c5 > 0);
          bar.classList.toggle('warn', !(fail + errors + c5) && c4 > 0);
          const outcome = [`${ok} succeeded`, ...(c4 ? [`${c4} returned 4xx`] : []), ...(c5 ? [`${c5} returned 5xx`] : []), ...(errors ? [`${errors} not sent`] : []), ...(skipped ? [`${skipped} skipped`] : [])].join(', ');
          const sent = n - errors - skipped;
          summary.replaceChildren(
            h('span', null, ui.value(n > total ? String(n) : `${n} of ${total}`), ` requests: ${outcome}`),
            h('span', null, 'Tests: ', ui.value(`${pass} passed`, pass ? 'ok' : 'muted'), ' ', ui.value(`${fail} failed`, fail ? 'err' : 'muted')),
            h('span', null, `Average ${sent ? fmtMs(Math.round(totalMs / Math.max(1, sent))) : '–'}`));
        },
      });
    } finally {
      const ms = Math.round(performance.now() - started);
      if (t && t.error) summary.append(h('span', null, ui.value(t.error, 'err')));
      summary.append(h('span', null, `${t && !t.stopped ? 'Finished' : 'Stopped'} in ${fmtMs(ms)}`));
      Object.assign(record, { durationMs: ms, stopped: !t || t.stopped, error: t ? t.error || '' : '' });
      lastRun = record;
      exportBar.hidden = !record.results.length;
      ctrl = null;
      runBtn.textContent = 'Run again';
      if (state.view === 'environments') renderSidebar();
      renderResolved();
    }
  }
}

/**
 * Runs a collection or folder: the Runner dialog and `python3 server.py run` both use this.
 * Values set by scripts carry through the whole run (like Postman), saved to files only with keepVars.
 * iterationData: rows of a data file, one per iteration (iterations = rows; a given count caps it).
 * Scripts steer the order with pm.execution.setNextRequest(name or id) (null ends the iteration, as in Postman)
 * and skip a request with pm.execution.skipRequest(). totals.error says why a run stopped early.
 */
export async function runCollection({ cid, folderId = null, iterations = 1, delay = 0, stopOnFail = false, keepVars = false, iterationData = null, signal, onResult = () => {}, envId = state.activeEnv, casesFor = null, only = null }) {
  // casesFor(item): the cases (rows of Automation test data) to send it with, [{ label, data, expect, bind }]; only(item): run it at all
  const col = state.cols[cid] || await withCol(cid);
  const folder = folderId ? locate(col, folderId) : null;
  if (folderId && !folder) throw new Error('That folder no longer exists.');
  const items = [];
  eachRequest(folder ? folder.item.item : col.item, (item, parents) => { if (!only || only(item)) items.push({ item, parents: [...(folder ? [...folder.parents, folder.item] : []), ...parents] }); });
  if (!items.length) throw new Error('There are no requests to run here.');
  const caseList = items.map(({ item }) => (casesFor ? casesFor(item) : null) || [{}]);
  const rows = iterationData == null ? null : normalizeDataRows(iterationData).rows;
  if (rows && !rows.length) throw new Error('The data file has no rows.');
  if (rows) iterations = Math.min(rows.length, DATA_ROWS_MAX, iterations == null ? rows.length : Math.max(1, iterations | 0 || rows.length));
  else iterations = Math.max(1, Math.min(1000, iterations | 0 || 1));
  delay = Math.max(0, Math.min(60000, delay | 0));
  const perIteration = caseList.reduce((a, c) => a + c.length, 0);
  const totals = { n: 0, pass: 0, fail: 0, errors: 0, skipped: 0, totalMs: 0, ok: 0, c4: 0, c5: 0, total: perIteration * iterations, iterations, stopped: false, error: '' };
  const maxSteps = perIteration * iterations + STEP_MAX;
  let runScopes = scopesFor(cid, envId);
  outer: for (let it = 0; it < iterations; it++) {
    const row = rows ? rows[it] : null;
    let idx = 0, step = 0;
    while (idx < items.length) {
      const { item, parents } = items[idx];
      let next = null; // the request's last case decides where the run goes next
      for (const [ci, testCase] of caseList[idx].entries()) {
      if (signal && signal.aborted) { totals.stopped = true; break outer; }
      if (totals.n >= maxSteps) {
        totals.stopped = true;
        totals.error = `Stopped after ${totals.n} requests: pm.execution.setNextRequest() kept the run going (a loop that never calls setNextRequest(null)?).`;
        break outer;
      }
      const ed = applyBind(fromItem(item), testCase.bind);
      const data = testCase.data ? { ...(row || {}), ...testCase.data } : row;
      const out = await execute({ ed, cid, itemId: item.id, iteration: it, iterationCount: iterations, iterationData: data, inRun: true,
        signal, persist: keepVars, runScopes: keepVars ? null : runScopes, envId });
      next = out.next;
      // a negative case (its test data expects a 4xx/5xx, e.g. a wrong password) never changes what later requests use
      if (!keepVars && out.scopes && !(testCase.expect >= 400)) {
        delete out.scopes.data; // the next iteration brings its own row
        // carry script values to the next request, except ones that decide where requests go (URL/Host)
        // (path and query values like /orders/{{id}} do carry: they can't change the server)
        const written = ['environment', 'collection', 'globals'].flatMap((sc) => Object.entries(out.scopes[sc]).map(([key, value]) => ({ key, value })));
        const { names, complete, urls, headerNames } = await urlVariableNames(written);
        for (const sc of ['environment', 'collection', 'globals']) {
          for (const k of new Set([...Object.keys(runScopes[sc]), ...Object.keys(out.scopes[sc])])) {
            if (!names.has(k) || runScopes[sc][k] === out.scopes[sc][k]) continue;
            if (complete && !headerNames.has(k) && !canMoveOrigin(k, urls, out.scopes, cid)) continue;
            if (Object.hasOwn(runScopes[sc], k)) out.scopes[sc][k] = runScopes[sc][k]; else delete out.scopes[sc][k];
            out.logs.push({ level: 'warn', text: `Not carried to the next request: ${sc} variable "${k}" decides where requests go.`, src: 'ApiMan' });
          }
        }
        runScopes = out.scopes;
      }
      totals.n++;
      const tp = out.tests.filter((x) => x.passed === true).length;
      const tf = out.tests.filter((x) => x.passed === false).length;
      totals.pass += tp; totals.fail += tf;
      if (out.skipped) totals.skipped++;
      else if (out.error) totals.errors++;
      else if (out.res.status >= 500) totals.c5++;
      else if (out.res.status >= 400) totals.c4++;
      else totals.ok++;
      if (out.res && !out.error) totals.totalMs += out.res.timeMs;
      await onResult({ it, idx, step, dataRow: rows ? it + 1 : null, item, parents, ed, out, tp, tf, totals, testCase, caseIndex: ci, cases: caseList[idx].length });
      step++;
      if (stopOnFail && (tf || out.error)) { totals.stopped = true; break outer; }
      if (delay) await new Promise((r) => { const tm = setTimeout(r, delay); if (signal) signal.addEventListener('abort', () => { clearTimeout(tm); r(); }, { once: true }); });
      }
      let nextIdx = idx + 1;
      if (next) {
        if (next.to === null) nextIdx = items.length; // setNextRequest(null): this iteration ends here
        else {
          const to = next.to;
          let j = items.findIndex((x) => x.item.id === to);
          if (j < 0) j = items.findIndex((x) => String(x.item.name ?? '') === to);
          if (j < 0) {
            totals.stopped = true;
            totals.error = `pm.execution.setNextRequest(${JSON.stringify(to)}) in "${item.name}": no request with that name or id in this run.`;
            break outer;
          }
          nextIdx = j;
        }
      }
      idx = nextIdx;
    }
  }
  return totals;
}

/** `python3 server.py run`: run what the server asks for, streaming each result back, then report the end. */
export async function headlessRun(job) {
  const post = (body) => api('POST', '/api/run-event', body).catch(() => {});
  try {
    if (job.envId !== undefined) setActiveEnv(job.envId || '');
    let folderId = null;
    if (job.folder) {
      const col = state.cols[job.cid] || await withCol(job.cid);
      const hits = [];
      const walk = (items) => items.forEach((it) => { if (isFolder(it)) { if (it.name === job.folder) hits.push(it); walk(it.item); } });
      walk(col.item);
      if (!hits.length) throw new Error(`No folder named "${job.folder}" in this collection.`);
      folderId = hits[0].id;
    }
    const rows = job.iterationData == null ? null : normalizeDataRows(job.iterationData).rows;
    const report = job.report && typeof job.report === 'object' ? job.report : {};
    const iterations = rows ? (job.iterations == null ? rows.length : Math.min(rows.length, Math.max(1, job.iterations | 0))) : job.iterations;
    const record = newRunRecord({ cid: job.cid, folderId, iterations, dataFile: rows ? { name: String(job.dataFile || 'data'), rows: rows.length, columns: normalizeDataRows(rows).columns } : null });
    const budget = report.html && report.bodies ? { left: REPORT_BODIES_BUDGET } : null;
    const started = performance.now();
    const totals = await runCollection({
      cid: job.cid, folderId, iterations, delay: job.delay, stopOnFail: !!job.bail, keepVars: false, iterationData: rows,
      onResult: (r) => {
        const rec = runResultRecord(r, budget);
        record.results.push(rec);
        return post({ type: 'result', result: publicResult(rec) });
      },
    });
    Object.assign(record, { durationMs: Math.round(performance.now() - started), stopped: totals.stopped, error: totals.error || '' });
    if (report.html) await post({ type: 'report', html: reportWithin(record, !!report.bodies, REPORT_HTML_MAX) });
    if (totals.error) await post({ type: 'fatal', error: totals.error });
    else await post({ type: 'done', totals });
  } catch (e) {
    await post({ type: 'fatal', error: e.message });
  }
}
