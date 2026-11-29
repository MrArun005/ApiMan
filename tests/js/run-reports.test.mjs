import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { BUILDER_LIMITS, cleanSpec, compareReportDef, compareRows, customReportDef, defaultSpec, exportReport, runReportDef, runRows, specRunCount } from '../../js/run-reports.js';

const ev = (suite, name, status, ms, extra = {}) => ({ t: 'test_end', suite, name, status, ms, ...extra });
const before = [ev('Orders', 'Create order', 'PASS', 120), ev('Orders', 'Cancel order', 'FAIL', 80, { message: 'expected 200' }), ev('Users', 'Login', 'PASS', 100), ev('Users', 'Old test', 'PASS', 10)];
const after = [ev('Orders', 'Create order', 'FAIL', 130, { message: 'expected 201 but got 500', tags: ['smoke'] }), ev('Orders', 'Cancel order', 'PASS', 90), ev('Users', 'Login', 'PASS', 400, { tags: ['smoke'] }), ev('Users', 'New test', 'SKIP', 0),
  { t: 'http', method: 'POST', url: 'http://localhost:8081/orders', status: 500, ms: 12, test: 'Create order' }, { t: 'http', method: 'GET', url: 'http://localhost:8081/x', error: 'refused', ms: 1 }];
const metaA = { project: 'p', projectName: 'Order service', started: 1_700_000_000, ended: 1_700_000_004, passed: 3, failed: 1, env: 'dev' };
const metaB = { project: 'p', projectName: 'Order service', started: 1_700_000_100, ended: 1_700_000_103, passed: 2, failed: 1, trigger: 'ci', branch: 'main' };

test('runRows reads tests and API calls, flagging failed calls', () => {
  const { tests, calls } = runRows(after);
  assert.equal(tests.length, 4);
  assert.deepEqual(tests.map((t) => t.status), ['Failed', 'Passed', 'Passed', 'Skipped']);
  assert.equal(calls.length, 2);
  assert.deepEqual(calls.map((c) => [c.status, c.bad]), [['500', true], ['Error', true]]);
});

test('compareRows names every change, breaks first', () => {
  const rows = compareRows(after, before);
  const by = Object.fromEntries(rows.map((r) => [r.test, r.change]));
  assert.deepEqual(by, { 'Create order': 'Broke', 'Cancel order': 'Fixed', Login: 'Slower', 'New test': 'New', 'Old test': 'Gone' });
  assert.equal(rows[0].change, 'Broke');
  assert.equal(rows[0].message, 'expected 201 but got 500');
});

test('cleanSpec keeps every value inside its options and limits', () => {
  const s = cleanSpec({ title: 'x'.repeat(500), runs: 'all', n: 9999, sections: ['tests', 'evil'], columns: 'no', rows: 1e9, size: 'A0', orientation: 'sideways', result: 'failed' });
  assert.equal(s.title.length, 120);
  assert.equal(s.runs, 'last');
  assert.equal(s.n, 10);
  assert.deepEqual(s.sections, ['tests']);
  assert.deepEqual(s.columns, defaultSpec().columns);
  assert.equal(s.rows, 500);
  assert.equal(s.size, 'A4');
  assert.equal(s.orientation, 'landscape');
  assert.equal(s.result, 'failed');
  assert.deepEqual(cleanSpec(undefined), defaultSpec());
  assert.equal(specRunCount(cleanSpec({ runs: 'n', n: 30 })), BUILDER_LIMITS.runs);
  assert.equal(specRunCount(cleanSpec({ runs: 'last', sections: ['compare'] })), 2);
});

test('customReportDef filters, caps rows and only adds the sections asked for', () => {
  const runs = [{ meta: metaB, events: after }, { meta: metaA, events: before }];
  const def = customReportDef({ runs: 'two', sections: ['tests', 'flaky', 'compare'], result: 'passed', tag: 'smoke', rows: 100 }, runs, 'Order service');
  const data = def.dataSources[0].data;
  assert.deepEqual(data.tests.map((t) => t.test), ['Login']);
  assert.deepEqual(data.flaky.map((t) => t.test).sort(), ['Cancel order', 'Create order']);
  const names = def.sections.body.items.map((i) => i.name);
  assert.ok(names.includes('TestsTable') && names.includes('FlakyTable') && names.includes('CompareTable'));
  assert.ok(!names.includes('Results') && !names.includes('CallsTable') && !names.includes('Tile0'));

  const many = Array.from({ length: 150 }, (_, i) => ev('S', `t${i}`, 'PASS', i));
  const capped = customReportDef({ sections: ['tests'], rows: 100, result: 'passed' }, [{ meta: metaA, events: many }]);
  assert.equal(capped.dataSources[0].data.tests.length, 100);
  assert.match(capped.sections.body.items.find((i) => i.name === 'TestsTitle').value, /first 100 of 150/);
  const portrait = customReportDef({ size: 'Letter', orientation: 'portrait', sections: [] }, [{ meta: metaA, events: [] }]);
  assert.equal(portrait.page.size, 'Letter');
  assert.equal(portrait.sections.body.items[0].name, 'Empty');
});

test('every report validates and renders with no network request', async () => {
  const rw = await import('../../vendor/reportwright/reportwright.js');
  const defs = [runReportDef(metaB, after), compareReportDef(metaB, after, metaA, before),
    customReportDef({ runs: 'two', sections: defaultSpec().sections.concat(['trend', 'slowest', 'flaky', 'calls', 'compare']), groupBy: 'suite', sort: 'slowest' }, [{ meta: metaB, events: after }, { meta: metaA, events: before }], 'Order service')];
  for (const def of defs) assert.deepEqual(rw.validate(def).errors, [], def.name);

  const root = new URL('../../', import.meta.url);
  const asked = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (u) => {
    const url = String(u);
    asked.push(url);
    if (!url.startsWith(root.href)) throw new Error(`network request: ${url}`);
    const path = fileURLToPath(url);
    try { return new Response(await readFile(path)); } catch { return new Response('', { status: 404 }); }
  };
  try {
    for (const def of defs) {
      const csv = await exportReport(def, 'csv', pathToFileURL(fileURLToPath(root)).href);
      assert.equal(typeof csv.data, 'string');
      const pdf = await exportReport(def, 'pdf', root.href);
      assert.equal(new TextDecoder().decode(pdf.data.slice(0, 5)), '%PDF-');
    }
  } finally { globalThis.fetch = realFetch; }
  assert.ok(asked.every((u) => u.startsWith(new URL('vendor/reportwright/', root).href)), asked.join('\n'));
});
