// Automation's reports, made with ReportWright (vendor/reportwright, loaded only when a report is made): a run report
// (its facts, the numbers, a results chart, every test and every API call) and the last two runs compared, as PDF,
// Excel, Word, PowerPoint, HTML or CSV.
// Pure: no DOM, and it imports only pure modules (tests/js loads it in Node); the engine is imported on demand.

// a report is a file of its own, read outside the app: it carries its own colours (ApiMan's light theme)
const C = { ink: '#16151F', ink2: '#45435A', muted: '#646280', line: '#E4E4F1', fill: '#F6F6FB', accent: '#4F46E5', ok: '#13795B', err: '#C42B3C', warn: '#B1530A' };
const PAGE_W = 842, PAGE_H = 595, M = 32, W = PAGE_W - 2 * M; // A4 landscape, in points

export const FORMATS = [
  { key: 'pdf', label: 'PDF', ext: 'pdf', type: 'application/pdf' },
  { key: 'xlsx', label: 'Excel', ext: 'xlsx', type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' },
  { key: 'docx', label: 'Word', ext: 'docx', type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' },
  { key: 'pptx', label: 'PowerPoint', ext: 'pptx', type: 'application/vnd.openxmlformats-officedocument.presentationml.presentation' },
  { key: 'html', label: 'HTML', ext: 'html', type: 'text/html' },
  { key: 'csv', label: 'CSV', ext: 'csv', type: 'text/csv' },
];

const fmtMs = (ms) => (ms == null ? '' : ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(ms < 10000 ? 2 : 1)} s`);
const when = (t) => (t ? new Date(t * 1000).toLocaleString(undefined, { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '');
const WORD = { PASS: 'Passed', FAIL: 'Failed', SKIP: 'Skipped', NOT_RUN: 'Not run' };

/** A run's events as rows: each test (suite, name, status, time, message) and each API call. */
export function runRows(events) {
  const tests = [], calls = [];
  for (const e of events || []) {
    if (e.t === 'test_end') tests.push({ suite: String(e.suite || ''), test: String(e.name || ''), status: WORD[e.status] || String(e.status || ''), time: fmtMs(e.ms), ms: e.ms || 0, message: String(e.message || '').slice(0, 500) });
    else if (e.t === 'http') calls.push({ method: String(e.method || ''), url: String(e.url || ''), status: e.error ? 'Error' : String(e.status ?? ''), bad: !!e.error || Number(e.status) >= 400, time: fmtMs(e.ms), test: String(e.test || '') });
  }
  return { tests, calls };
}

const facts = (meta) => [meta.env ? `Environment ${meta.env}` : null, meta.branch ? `Branch ${meta.branch}` : null,
  meta.trigger ? { manual: 'Manual run', all: 'Run all projects', ci: 'Run in CI' }[meta.trigger] || null : null,
  meta.robot ? `Robot Framework ${meta.robot}` : null].filter(Boolean).join('  ·  ');
const statusColor = '=IIf(Fields.status = "Failed" Or Fields.status = "Error", "' + C.err + '", IIf(Fields.status = "Passed", "' + C.ok + '", "' + C.muted + '"))';
const head = (labels, widths, align = []) => [{ height: 22, style: { backgroundColor: C.fill }, cells: labels.map((v, i) => ({ value: v, style: { fontWeight: 'bold', color: C.ink2, fontSize: 8.5, padding: [4, 6, 4, 6], textAlign: align[i] || 'left' } })) }];
const cell = (value, extra = {}) => ({ value, style: { fontSize: 8.5, color: C.ink, padding: [4, 6, 4, 6], borderBottom: `0.5pt solid ${C.line}`, ...extra } });
const text = (name, x, y, w, h, value, style = {}) => ({ type: 'textbox', name, x, y, w, h, value, canGrow: true, style: { color: C.ink, fontSize: 9, ...style } });
/** A stat tile: a soft box, a small label, a big number in its tone. */
const tile = (i, n, label, value, color = C.ink) => {
  const gap = 10, w = (W - gap * (n - 1)) / n, x = i * (w + gap), y = 24;
  return [{ type: 'shape', name: `Tile${i}`, shape: 'rect', x, y, w, h: 54, style: { fill: C.fill, stroke: C.fill, radius: 6 } },
    text(`TileLabel${i}`, x + 10, y + 8, w - 20, 12, label, { fontSize: 8, color: C.muted, fontWeight: 'bold' }),
    text(`TileValue${i}`, x + 10, y + 22, w - 20, 24, value, { fontSize: 18, fontWeight: 'bold', color })];
};
const pageHeader = (title, sub) => ({ height: 56, items: [
  { type: 'shape', name: 'Accent', shape: 'rect', x: 0, y: 0, w: 28, h: 4, style: { fill: C.accent, stroke: C.accent, radius: 2 } },
  text('Title', 0, 10, W - 160, 24, title, { fontSize: 17, fontWeight: 'bold' }),
  text('Brand', W - 160, 14, 160, 14, 'ApiMan', { fontSize: 9, color: C.accent, fontWeight: 'bold', textAlign: 'right' }),
  text('Sub', 0, 36, W, 14, sub, { fontSize: 8.5, color: C.muted }),
], printOnFirstPage: true });
const pageFooter = { height: 18, items: [
  text('FooterLeft', 0, 2, W / 2, 12, 'Made with ApiMan and ReportWright', { fontSize: 7.5, color: C.muted }),
  text('FooterRight', W / 2, 2, W / 2, 12, '="Page " & Globals.PageNumber & " of " & Globals.TotalPages', { fontSize: 7.5, color: C.muted, textAlign: 'right' }),
] };
const base = (name) => ({ $schema: 'reportwright/report@1', name, locale: 'en-US', page: { size: 'A4', orientation: 'landscape', margins: [M, M, M, M] }, styles: { base: { fontFamily: 'Inter' } } });

/** One run: the numbers, a results chart, every test (failures first) and every API call. meta: the run's meta. */
export function runReportDef(meta, events) {
  const { tests, calls } = runRows(events);
  const n = (s) => tests.filter((t) => t.status === s).length;
  const passed = n('Passed'), failed = n('Failed'), skipped = tests.length - passed - failed;
  const ms = meta.ended && meta.started ? (meta.ended - meta.started) * 1000 : tests.reduce((a, t) => a + t.ms, 0);
  const rate = tests.length ? Math.round((passed / tests.length) * 100) : 0;
  const ordered = [...tests.filter((t) => t.status === 'Failed'), ...tests.filter((t) => t.status !== 'Failed')];
  const kind = meta.kind === 'collection' ? 'Collection run' : 'Robot Framework run';
  const testW = [150, 230, 64, 60, W - 504], callW = [60, W - 318, 60, 60, 138];
  return {
    ...base(`${meta.projectName || meta.project || 'Run'} run report`),
    dataSources: [{ name: 'run', type: 'json', data: { tests: ordered, calls, summary: [
      { label: 'Passed', n: passed }, { label: 'Failed', n: failed }, { label: 'Skipped', n: skipped }] } }],
    dataSets: [
      { name: 'Tests', source: 'run', path: '$.tests', detectDates: false },
      { name: 'Calls', source: 'run', path: '$.calls', detectDates: false },
      { name: 'Summary', source: 'run', path: '$.summary' },
    ],
    sections: {
      pageHeader: pageHeader(`${meta.projectName || meta.project || 'Run'}: ${WORD[{ passed: 'PASS', failed: 'FAIL' }[meta.status]] || meta.status || ''}`, `${kind}  ·  ${when(meta.started)}${facts(meta) ? `  ·  ${facts(meta)}` : ''}`),
      body: { items: [
        text('Intro', 0, 0, W, 14, `${tests.length} test${tests.length === 1 ? '' : 's'} in ${fmtMs(ms)}, ${calls.length} API call${calls.length === 1 ? '' : 's'}.`, { fontSize: 9, color: C.ink2 }),
        ...tile(0, 5, 'TESTS', String(tests.length)), ...tile(1, 5, 'PASSED', String(passed), C.ok), ...tile(2, 5, 'FAILED', String(failed), failed ? C.err : C.ink),
        ...tile(3, 5, 'PASS RATE', `${rate}%`, rate === 100 ? C.ok : rate >= 70 ? C.warn : C.err), ...tile(4, 5, 'DURATION', fmtMs(ms)),
        // columns, not a donut: a donut with one full slice (every test passed) isn't drawn by ReportWright 1.0.1
        { type: 'chart', name: 'Results', chartType: 'column', x: 0, y: 92, w: 220, h: 150, dataSet: 'Summary', title: 'Results', category: '=Fields.label', legend: 'none', showValues: true,
          series: [{ name: 'Tests', value: '=Fields.n' }], pointColor: `=IIf(Fields.label = "Passed", "${C.ok}", IIf(Fields.label = "Failed", "${C.err}", "${C.muted}"))`, fontSize: 8 },
        text('TestsTitle', 240, 92, W - 240, 16, 'Tests', { fontSize: 11, fontWeight: 'bold' }),
        { type: 'table', name: 'TestsTable', x: 240, y: 112, w: W - 240, h: 44, dataSet: 'Tests', repeatHeader: true,
          columns: testW.map((width) => ({ width: width * ((W - 240) / W) })),
          header: head(['Suite', 'Test', 'Result', 'Time', 'Message'], testW, ['left', 'left', 'left', 'right']),
          detail: [{ height: 18, cells: [cell('=Fields.suite', { color: C.muted }), cell('=Fields.test', { fontWeight: 'bold' }), cell('=Fields.status', { color: statusColor, fontWeight: 'bold' }),
            cell('=Fields.time', { textAlign: 'right', color: C.muted }), cell('=Fields.message', { color: C.err })] }] },
        text('CallsTitle', 0, 260, W, 16, calls.length ? 'API calls' : 'API calls: none in this run', { fontSize: 11, fontWeight: 'bold' }),
        { type: 'table', name: 'CallsTable', x: 0, y: 280, w: W, h: 44, dataSet: 'Calls', repeatHeader: true, columns: callW.map((width) => ({ width })),
          header: head(['Method', 'URL', 'Status', 'Time', 'Test'], callW, ['left', 'left', 'right', 'right']),
          detail: [{ height: 18, cells: [cell('=Fields.method', { fontWeight: 'bold', color: C.accent }), cell('=Fields.url', { fontFamily: 'JetBrains Mono', fontSize: 8 }),
            cell('=Fields.status', { textAlign: 'right', fontWeight: 'bold', color: `=IIf(Fields.bad, "${C.err}", "${C.ok}")` }),
            cell('=Fields.time', { textAlign: 'right', color: C.muted }), cell('=Fields.test', { color: C.muted })] }] },
      ] },
      pageFooter,
    },
  };
}

/** The last two runs: every test, before and after, what changed (fixed, broke, slower, faster, new, gone). */
export function compareRows(latestEvents, previousEvents) {
  const a = runRows(previousEvents).tests, b = runRows(latestEvents).tests;
  const key = (t) => `${t.suite} › ${t.test}`;
  const before = new Map(a.map((t) => [key(t), t])), after = new Map(b.map((t) => [key(t), t]));
  const rows = [];
  for (const k of new Set([...after.keys(), ...before.keys()])) {
    const x = before.get(k), y = after.get(k);
    let change = 'Same';
    if (!x) change = 'New';
    else if (!y) change = 'Gone';
    else if (x.status !== 'Failed' && y.status === 'Failed') change = 'Broke';
    else if (x.status === 'Failed' && y.status === 'Passed') change = 'Fixed';
    else if (x.ms > 50 && y.ms > x.ms * 1.5) change = 'Slower';
    else if (y.ms > 50 && x.ms > y.ms * 1.5) change = 'Faster';
    rows.push({ suite: (y || x).suite, test: (y || x).test, before: x ? x.status : '–', after: y ? y.status : '–', change,
      timeBefore: x ? x.time : '', timeAfter: y ? y.time : '', message: y && y.status === 'Failed' ? y.message : '' });
  }
  const order = { Broke: 0, Fixed: 1, Slower: 2, New: 3, Gone: 4, Faster: 5, Same: 6 };
  return rows.sort((p, q) => order[p.change] - order[q.change]);
}

export function compareReportDef(latestMeta, latestEvents, previousMeta, previousEvents) {
  const rows = compareRows(latestEvents, previousEvents);
  const count = (c) => rows.filter((r) => r.change === c).length;
  const cw = [140, 220, 64, 64, 64, 60, 60, W - 672];
  const changeColor = `=IIf(Fields.change = "Broke", "${C.err}", IIf(Fields.change = "Fixed", "${C.ok}", IIf(Fields.change = "Slower", "${C.warn}", "${C.muted}")))`;
  return {
    ...base(`${latestMeta.projectName || latestMeta.project} last two runs`),
    dataSources: [{ name: 'cmp', type: 'json', data: { rows } }],
    dataSets: [{ name: 'Rows', source: 'cmp', path: '$.rows', detectDates: false }],
    sections: {
      pageHeader: pageHeader(`${latestMeta.projectName || latestMeta.project}: the last two runs`, `${when(previousMeta.started)}  →  ${when(latestMeta.started)}`),
      body: { items: [
        ...tile(0, 5, 'BROKE', String(count('Broke')), count('Broke') ? C.err : C.ink), ...tile(1, 5, 'FIXED', String(count('Fixed')), count('Fixed') ? C.ok : C.ink),
        ...tile(2, 5, 'SLOWER', String(count('Slower')), count('Slower') ? C.warn : C.ink), ...tile(3, 5, 'NEW OR GONE', String(count('New') + count('Gone'))),
        ...tile(4, 5, 'UNCHANGED', String(count('Same') + count('Faster'))),
        text('Intro', 0, 0, W, 14, `${rows.length} test${rows.length === 1 ? '' : 's'} compared: the run before (${(previousMeta.passed || 0)} passed, ${(previousMeta.failed || 0)} failed) and the latest (${(latestMeta.passed || 0)} passed, ${(latestMeta.failed || 0)} failed).`, { fontSize: 9, color: C.ink2 }),
        { type: 'table', name: 'Compare', x: 0, y: 92, w: W, h: 44, dataSet: 'Rows', repeatHeader: true, columns: cw.map((width) => ({ width })),
          header: head(['Suite', 'Test', 'Before', 'After', 'Change', 'Time before', 'Time after', 'Message'], cw, ['left', 'left', 'left', 'left', 'left', 'right', 'right']),
          detail: [{ height: 18, cells: [cell('=Fields.suite', { color: C.muted }), cell('=Fields.test', { fontWeight: 'bold' }),
            cell('=Fields.before', { color: '=IIf(Fields.before = "Failed", "' + C.err + '", "' + C.ink2 + '")' }), cell('=Fields.after', { color: '=IIf(Fields.after = "Failed", "' + C.err + '", "' + C.ink2 + '")' }),
            cell('=Fields.change', { fontWeight: 'bold', color: changeColor }), cell('=Fields.timeBefore', { textAlign: 'right', color: C.muted }),
            cell('=Fields.timeAfter', { textAlign: 'right', color: C.muted }), cell('=Fields.message', { color: C.err })] }] },
      ] },
      pageFooter,
    },
  };
}

let engine = null;
/** The engine and its fonts, loaded once, when the first report is made. base: where ApiMan is served from. */
async function loadEngine(baseUrl) {
  if (!engine) {
    engine = import(new URL('vendor/reportwright/reportwright.js', baseUrl).href).then(async (rw) => {
      // PDFs carry only the glyphs they use: HarfBuzz's subsetter, served next to the fonts
      const wasm = new Uint8Array(await (await fetch(new URL('vendor/reportwright/fonts/harfbuzz-subset.wasm', baseUrl).href)).arrayBuffer());
      return { rw, fonts: rw.defaultFontStore({ fontsUrl: new URL('vendor/reportwright/fonts/', baseUrl).href }), subset: rw.createSubsetter(() => wasm) };
    });
    engine.catch(() => { engine = null; });
  }
  return engine;
}

/** A report definition rendered to one format: { bytes or text, type, ext }. No network: data is inline, fetch refuses. */
export async function exportReport(def, format, baseUrl) {
  const { rw, fonts, subset } = await loadEngine(baseUrl);
  const f = FORMATS.find((x) => x.key === format) || FORMATS[0];
  const model = await rw.render(def, { fontStore: fonts, exportData: true, fetch: () => { throw new Error('Reports make no network requests.'); } });
  const title = def.name;
  const data = f.key === 'pdf' ? await rw.exportPdf(model, { fonts, title, subset })
    : f.key === 'xlsx' ? await rw.exportXlsx(model, { fonts })
      : f.key === 'docx' ? await rw.exportDocx(model, { fonts, subset })
        : f.key === 'pptx' ? await rw.exportPptx(model, { fonts, subset })
          : f.key === 'html' ? await rw.exportHtml(model, { fonts, title, subset })
            : rw.exportCsv(model);
  return { data, type: f.type, ext: f.ext };
}

// ============================== The report builder: a report designed from options ==============================
// Everything a report can hold, as options: which runs, which sections, the tests table's columns, filters, grouping
// and sort, page size and orientation. The limits keep any choice light: at most 30 runs, a row cap per table.
export const BUILDER_LIMITS = { runs: 30, rows: 5000, calls: 2000 };
export const BUILDER_SECTIONS = [
  ['summary', 'Summary tiles'], ['chart', 'Results chart'], ['trend', 'Pass rate per run'], ['tests', 'Tests'], ['failures', 'Failures'],
  ['slowest', 'Slowest tests (10)'], ['flaky', 'Flaky tests'], ['calls', 'API calls'], ['compare', 'The last two runs compared'],
];
export const BUILDER_COLUMNS = [['run', 'Run'], ['suite', 'Suite'], ['test', 'Test'], ['status', 'Result'], ['time', 'Time'], ['tags', 'Tags'], ['message', 'Message']];
export const defaultSpec = () => ({
  title: '', runs: 'last', n: 10, sections: ['summary', 'chart', 'tests', 'failures'], columns: ['suite', 'test', 'status', 'time', 'message'],
  result: 'all', suite: '', tag: '', groupBy: 'none', sort: 'order', rows: 500, size: 'A4', orientation: 'landscape',
});
/** A spec from anywhere (a saved template, the form) with every value inside its options and limits. */
export function cleanSpec(s = {}) {
  const d = defaultSpec(), one = (v, ok, def) => (ok.includes(v) ? v : def);
  const keys = (list, all) => (Array.isArray(list) ? list.filter((k) => all.some(([a]) => a === k)) : null);
  return {
    title: String(s.title ?? '').slice(0, 120), runs: one(s.runs, ['last', 'two', 'n'], d.runs), n: one(Number(s.n), [5, 10, 20, 30], d.n),
    sections: keys(s.sections, BUILDER_SECTIONS) ?? d.sections, columns: keys(s.columns, BUILDER_COLUMNS) ?? d.columns,
    result: one(s.result, ['all', 'failed', 'passed', 'skipped'], d.result), suite: String(s.suite ?? '').slice(0, 80), tag: String(s.tag ?? '').slice(0, 80),
    groupBy: one(s.groupBy, ['none', 'suite', 'status', 'run'], d.groupBy), sort: one(s.sort, ['order', 'slowest', 'name', 'status'], d.sort),
    rows: one(Number(s.rows), [100, 500, 1000, 5000], d.rows), size: one(s.size, ['A4', 'Letter'], d.size), orientation: one(s.orientation, ['landscape', 'portrait'], d.orientation),
  };
}
/** How many runs a spec needs (newest first). */
export const specRunCount = (spec) => (spec.runs === 'last' ? (spec.sections.includes('compare') ? 2 : 1) : spec.runs === 'two' ? 2 : Math.min(spec.n, BUILDER_LIMITS.runs));

/** The report a spec describes, over runs [{ meta, events }] newest first. */
export function customReportDef(specIn, runs, projectName = '') {
  const spec = cleanSpec(specIn);
  const pw = spec.size === 'Letter' ? (spec.orientation === 'landscape' ? 792 : 612) : (spec.orientation === 'landscape' ? 842 : 595);
  const width = pw - 2 * M;
  const label = (m) => when(m.started);
  // every test of every run, with its run, tags kept for the filter
  const all = [];
  for (const { meta, events } of runs) {
    for (const e of events || []) if (e.t === 'test_end') all.push({ run: label(meta), started: meta.started || 0, suite: String(e.suite || ''), test: String(e.name || ''), status: WORD[e.status] || String(e.status || ''), ms: e.ms || 0, time: fmtMs(e.ms), tags: (e.tags || []).join(', '), message: String(e.message || '').slice(0, 500) });
  }
  const want = { failed: 'Failed', passed: 'Passed', skipped: 'Skipped' }[spec.result];
  let tests = all.filter((t) => (!want || t.status === want) && (!spec.suite || t.suite.toLowerCase().includes(spec.suite.toLowerCase())) && (!spec.tag || t.tags.toLowerCase().split(', ').includes(spec.tag.toLowerCase())));
  const sorters = { slowest: (a, b) => b.ms - a.ms, name: (a, b) => a.test.localeCompare(b.test), status: (a, b) => a.status.localeCompare(b.status), order: () => 0 };
  tests = [...tests].sort(sorters[spec.sort]);
  const matched = tests.length, capped = matched > spec.rows;
  tests = tests.slice(0, spec.rows);
  const failures = all.filter((t) => t.status === 'Failed').slice(0, spec.rows);
  const slowest = [...all].sort((a, b) => b.ms - a.ms).slice(0, 10);
  const byTest = new Map();
  for (const t of all) { const k = `${t.suite} › ${t.test}`; const x = byTest.get(k) || { suite: t.suite, test: t.test, passed: 0, failed: 0 }; if (t.status === 'Passed') x.passed++; if (t.status === 'Failed') x.failed++; byTest.set(k, x); }
  const flaky = [...byTest.values()].filter((x) => x.passed && x.failed).sort((a, b) => b.failed - a.failed).slice(0, spec.rows);
  const calls = [];
  for (const { meta, events } of runs) for (const e of events || []) if (e.t === 'http' && calls.length < BUILDER_LIMITS.calls) calls.push({ run: label(meta), method: String(e.method || ''), url: String(e.url || ''), status: e.error ? 'Error' : String(e.status ?? ''), bad: !!e.error || Number(e.status) >= 400, time: fmtMs(e.ms), test: String(e.test || '') });
  const short = (m) => new Date((m.started || 0) * 1000).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
  const trend = [...runs].reverse().map(({ meta }) => { const n = (meta.passed || 0) + (meta.failed || 0); return { run: short(meta), rate: n ? Math.round(((meta.passed || 0) / n) * 100) : 0 }; });
  const cmp = runs.length >= 2 ? compareRows(runs[0].events, runs[1].events) : [];
  const passed = all.filter((t) => t.status === 'Passed').length, failed = all.filter((t) => t.status === 'Failed').length;
  const durs = runs.map(({ meta }) => (meta.ended && meta.started ? (meta.ended - meta.started) * 1000 : 0)).filter(Boolean);
  const has = (k) => spec.sections.includes(k);

  // the sections, one under another: a table that grows pushes what follows down (and onto new pages)
  const items = [];
  let y = 0;
  const title = (name, t) => { items.push(text(name, 0, y, width, 16, t, { fontSize: 11, fontWeight: 'bold' })); y += 20; };
  const table = (name, set, cols) => {
    const total = cols.reduce((a, c) => a + c.w, 0), k = width / total;
    items.push({ type: 'table', name, x: 0, y, w: width, h: 44, dataSet: set, repeatHeader: true, columns: cols.map((c) => ({ width: c.w * k })),
      header: head(cols.map((c) => c.label), [], cols.map((c) => c.align || 'left')), detail: [{ height: 18, cells: cols.map((c) => cell(`=Fields.${c.key}`, c.style || {})) }],
      ...(spec.groupBy !== 'none' && set === 'Tests' ? { groups: [{ expr: `=Fields.${spec.groupBy}`, name: 'G', header: [{ height: 20, style: { backgroundColor: C.fill }, cells: cols.map((c, i) => (i === 0 ? { value: `=Fields.${spec.groupBy} & "  (" & Count(Fields.test) & ")"`, colSpan: cols.length, style: { fontWeight: 'bold', fontSize: 9, color: C.accent, padding: [4, 6, 4, 6] } } : null)) }] }] } : {}) });
    y += 70;
  };
  if (has('summary')) {
    const rate = all.length ? Math.round((passed / all.length) * 100) : 0;
    const tiles = [['RUNS', String(runs.length)], ['TESTS RUN', String(all.length)], ['PASSED', String(passed), C.ok], ['FAILED', String(failed), failed ? C.err : C.ink],
      ['PASS RATE', `${rate}%`, rate === 100 ? C.ok : rate >= 70 ? C.warn : C.err], ['AVERAGE RUN', durs.length ? fmtMs(durs.reduce((a, b) => a + b, 0) / durs.length) : '–']];
    const gap = 10, w = (width - gap * (tiles.length - 1)) / tiles.length;
    tiles.forEach(([l, v, c], i) => { const x = i * (w + gap);
      items.push({ type: 'shape', name: `Tile${i}`, shape: 'rect', x, y, w, h: 54, style: { fill: C.fill, stroke: C.fill, radius: 6 } },
        text(`TileLabel${i}`, x + 10, y + 8, w - 20, 12, l, { fontSize: 8, color: C.muted, fontWeight: 'bold' }), text(`TileValue${i}`, x + 10, y + 22, w - 20, 24, v, { fontSize: 18, fontWeight: 'bold', color: c || C.ink })); });
    y += 70;
  }
  if (has('chart') || (has('trend') && runs.length > 1)) {
    const half = has('chart') && has('trend') && runs.length > 1 ? (width - 20) / 2 : width;
    if (has('chart')) items.push({ type: 'chart', name: 'Results', chartType: 'column', x: 0, y, w: half, h: 160, dataSet: 'Summary', title: 'Results', category: '=Fields.label', legend: 'none', showValues: true,
      series: [{ name: 'Tests', value: '=Fields.n' }], pointColor: `=IIf(Fields.label = "Passed", "${C.ok}", IIf(Fields.label = "Failed", "${C.err}", "${C.muted}"))`, fontSize: 8 });
    if (has('trend') && runs.length > 1) items.push({ type: 'chart', name: 'Trend', chartType: 'line', x: has('chart') ? half + 20 : 0, y, w: half, h: 160, dataSet: 'Trend', title: 'Pass rate per run (%)', category: '=Fields.run', legend: 'none', showValues: true,
      series: [{ name: 'Pass rate', value: '=Fields.rate', color: C.accent }], fontSize: 8 });
    y += 180;
  }
  const colDefs = { run: { label: 'Run', w: 120, style: { color: C.muted } }, suite: { label: 'Suite', w: 140, style: { color: C.muted } }, test: { label: 'Test', w: 220, style: { fontWeight: 'bold' } },
    status: { label: 'Result', w: 64, style: { color: statusColor, fontWeight: 'bold' } }, time: { label: 'Time', w: 60, align: 'right', style: { textAlign: 'right', color: C.muted } },
    tags: { label: 'Tags', w: 110, style: { color: C.muted } }, message: { label: 'Message', w: 240, style: { color: C.err } } };
  if (has('tests')) { title('TestsTitle', `Tests${want ? `: ${want.toLowerCase()} only` : ''}${capped ? ` (the first ${spec.rows} of ${matched})` : ''}`); table('TestsTable', 'Tests', spec.columns.map((k) => ({ key: k, ...colDefs[k] }))); }
  if (has('failures')) { title('FailuresTitle', failures.length ? 'Failures' : 'Failures: none'); if (failures.length) table('FailuresTable', 'Failures', ['run', 'suite', 'test', 'message'].map((k) => ({ key: k, ...colDefs[k] }))); }
  if (has('slowest')) { title('SlowTitle', 'Slowest tests'); table('SlowTable', 'Slowest', ['test', 'suite', 'run', 'time'].map((k) => ({ key: k, ...colDefs[k] }))); }
  if (has('flaky')) { title('FlakyTitle', flaky.length ? 'Flaky tests (passed and failed in these runs)' : 'Flaky tests: none in these runs');
    if (flaky.length) table('FlakyTable', 'Flaky', [{ key: 'test', ...colDefs.test }, { key: 'suite', ...colDefs.suite }, { key: 'passed', label: 'Passed', w: 60, align: 'right', style: { textAlign: 'right', color: C.ok } }, { key: 'failed', label: 'Failed', w: 60, align: 'right', style: { textAlign: 'right', color: C.err } }]); }
  if (has('calls')) { title('CallsTitle', calls.length ? 'API calls' : 'API calls: none');
    if (calls.length) table('CallsTable', 'Calls', [{ key: 'method', label: 'Method', w: 56, style: { fontWeight: 'bold', color: C.accent } }, { key: 'url', label: 'URL', w: 330, style: { fontFamily: 'JetBrains Mono', fontSize: 8 } },
      { key: 'status', label: 'Status', w: 56, align: 'right', style: { textAlign: 'right', fontWeight: 'bold', color: `=IIf(Fields.bad, "${C.err}", "${C.ok}")` } }, { key: 'time', label: 'Time', w: 56, align: 'right', style: { textAlign: 'right', color: C.muted } },
      { key: 'test', label: 'Test', w: 160, style: { color: C.muted } }, { key: 'run', ...colDefs.run }]); }
  if (has('compare') && cmp.length) { title('CompareTitle', 'The last two runs');
    table('CompareTable', 'Compare', [{ key: 'test', ...colDefs.test }, { key: 'before', label: 'Before', w: 64 }, { key: 'after', label: 'After', w: 64 },
      { key: 'change', label: 'Change', w: 64, style: { fontWeight: 'bold', color: `=IIf(Fields.change = "Broke", "${C.err}", IIf(Fields.change = "Fixed", "${C.ok}", IIf(Fields.change = "Slower", "${C.warn}", "${C.muted}")))` } },
      { key: 'timeBefore', label: 'Time before', w: 70, align: 'right', style: { textAlign: 'right', color: C.muted } }, { key: 'timeAfter', label: 'Time after', w: 70, align: 'right', style: { textAlign: 'right', color: C.muted } }]); }

  const name = spec.title || `${projectName || 'Automation'} report`;
  const span = runs.length > 1 ? `${runs.length} runs, ${label(runs[runs.length - 1].meta)} to ${label(runs[0].meta)}` : runs.length ? `Run of ${label(runs[0].meta)}` : 'No runs';
  const filters = [want ? `${want} tests` : null, spec.suite ? `suite contains “${spec.suite}”` : null, spec.tag ? `tag ${spec.tag}` : null].filter(Boolean).join(', ');
  const header = pageHeader(name, `${projectName ? `${projectName}  ·  ` : ''}${span}${filters ? `  ·  ${filters}` : ''}`);
  header.items.forEach((it) => { if (it.name === 'Title') it.w = width - 160; if (it.name === 'Brand') it.x = width - 160; if (it.name === 'Sub') it.w = width; });
  const footer = JSON.parse(JSON.stringify(pageFooter));
  footer.items[0].w = width / 2; footer.items[1].x = width / 2; footer.items[1].w = width / 2;
  return {
    $schema: 'reportwright/report@1', name, locale: 'en-US', page: { size: spec.size, orientation: spec.orientation, margins: [M, M, M, M] }, styles: { base: { fontFamily: 'Inter' } },
    dataSources: [{ name: 'b', type: 'json', data: { tests, failures, slowest, flaky, calls, trend, compare: cmp,
      summary: [{ label: 'Passed', n: passed }, { label: 'Failed', n: failed }, { label: 'Skipped', n: all.length - passed - failed }] } }],
    dataSets: ['Tests:tests', 'Failures:failures', 'Slowest:slowest', 'Flaky:flaky', 'Calls:calls', 'Trend:trend', 'Compare:compare', 'Summary:summary']
      .map((x) => { const [n, p] = x.split(':'); return { name: n, source: 'b', path: `$.${p}`, detectDates: false }; }),
    sections: { pageHeader: header, body: { items: items.length ? items : [text('Empty', 0, 0, width, 16, 'Choose at least one section.', { color: C.muted })] }, pageFooter: footer },
  };
}
