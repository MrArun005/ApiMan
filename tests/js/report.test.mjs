import { test } from 'node:test';
import assert from 'node:assert/strict';
import { runResultRecord, publicResult, runReportHtml, runReportJson, runReportJunit, reportWithin } from '../../js/report.js';

const outOk = (patch = {}) => ({
  wire: { method: 'POST', url: 'https://ada:pw@h.example/x?api_key=SECRET&page=2&token=T', headers: [['Authorization', 'Bearer T'], ['X-Plain', 'p']], body: { kind: 'text', text: 'req-body' } },
  res: { status: 201, reason: '', timeMs: 12, size: 9, headers: [['Set-Cookie', 's=1'], ['Content-Type', 'text/plain']], body: 'resp-body' },
  tests: [{ name: 'created', passed: true }, { name: 'has <id>', passed: false, error: 'expected "a" & got <b>' }],
  logs: [{ level: 'log', text: 'noise' }, { level: 'error', text: 'boom', src: 'Tests' }],
  warnings: ['w1'],
  ...patch,
});
const record = (patch, budget) => runResultRecord({ it: 0, dataRow: null, parents: [{ name: 'Orders' }], ed: { name: 'Create <order>', method: 'POST', url: 'u' }, out: outOk(patch) }, budget);
const run = (results, patch = {}) => ({ collection: 'Shop & Co', environment: 'Staging', iterations: 1, startedAt: '2026-01-02T03:04:05Z', durationMs: 1500, results, ...patch });

test('runResultRecord: what a finished request becomes', () => {
  const r = record();
  assert.deepEqual({ ...r, request: undefined, response: undefined }, {
    iteration: 1, dataRow: null, name: 'Create <order>', path: ['Orders'], method: 'POST', url: 'https://ada:pw@h.example/x?api_key=SECRET&page=2&token=T',
    status: 201, reason: 'Created', timeMs: 12, size: 9, error: '', skipped: false, warnings: ['w1'],
    tests: [{ name: 'created', passed: true, error: '' }, { name: 'has <id>', passed: false, error: 'expected "a" & got <b>' }],
    logs: ['Tests: boom'], request: undefined, response: undefined,
  });
  assert.equal(r.request, null); // no budget: no bodies kept
  const failed = runResultRecord({ it: 1, dataRow: 3, parents: [], ed: { name: 'n', method: 'GET', url: 'https://e/u' }, out: { error: 'refused', tests: [] } });
  assert.deepEqual([failed.status, failed.reason, failed.url, failed.iteration, failed.dataRow], [null, '', 'https://e/u', 2, 3]);
});

test('bodies are kept only within the budget, and cut at 64 KB', () => {
  const budget = { left: 1e6 };
  const big = record({ res: { ...outOk().res, body: 'x'.repeat(70000) } }, budget);
  assert.equal(big.request.body, 'req-body');
  assert.match(big.response.body, /^x{65536}\n… \(cut at 64\.0 KB\)$/);
  assert.ok(budget.left < 1e6);
  assert.equal(record({}, { left: 0 }).request, null);
});

test('publicResult masks URL secrets always, and headers whenever bodies are included', () => {
  const r = record({}, { left: 1e6 });
  const plain = publicResult(r);
  assert.equal(plain.url, 'https://ada:•••@h.example/x?api_key=•••&page=2&token=•••');
  assert.equal('request' in plain, false);
  const withBodies = publicResult(r, true);
  assert.deepEqual(withBodies.request.headers, [['Authorization', '•••'], ['X-Plain', 'p']]);
  assert.deepEqual(withBodies.response.headers, [['Set-Cookie', '•••'], ['Content-Type', 'text/plain']]);
  assert.equal(publicResult({ ...r, url: 'not a url ?token=x' }).url, 'not a url ?token=x');
  assert.equal(publicResult({ ...r, url: 'https://h/x?page=1' }).url, 'https://h/x?page=1'); // nothing secret: unchanged
});

test('HTML report: self-contained, every value escaped, secrets masked', () => {
  const html = runReportHtml(run([record({}, { left: 1e6 })]), { bodies: true });
  assert.match(html, /<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">/);
  assert.ok(!/<script/i.test(html));
  assert.ok(html.includes('<title>Shop &amp; Co: run report</title>'));
  assert.ok(html.includes('Create &lt;order&gt;') && !html.includes('Create <order>'));
  assert.ok(html.includes('expected &quot;a&quot; &amp; got &lt;b&gt;'));
  assert.ok(!html.includes('SECRET') && !html.includes('Bearer T'));
  assert.ok(html.includes('<article data-failed>'));
});

test('HTML report shrinks to fit: first without bodies, then only the failures', () => {
  const ok = record({ tests: [{ name: 'fine', passed: true }] }, { left: 1e6 });
  const bad = record({}, { left: 1e6 });
  const r = run([ok, bad]);
  const full = reportWithin(r, true, 1e9);
  assert.ok(full.includes('Request headers and body'));
  const noBodies = runReportHtml(r, { bodies: false });
  const small = reportWithin(r, true, new Blob([noBodies]).size + 200);
  assert.ok(!small.includes('Request headers and body') && small.includes('Headers and bodies were left out'));
  const tiny = reportWithin(r, true, 10);
  assert.ok(tiny.includes('Only the requests that failed are listed'));
  assert.equal((tiny.match(/<article/g) || []).length, 1);
});

test('JSON report: totals and masked results', () => {
  const j = JSON.parse(runReportJson(run([record(), record({ error: 'down', res: null, tests: [] })], { stopped: true })));
  assert.deepEqual([j.collection, j.environment, j.seconds, j.passed, j.failed, j.requestErrors, j.stopped], ['Shop & Co', 'Staging', 1.5, 1, 1, 1, true]);
  assert.equal(j.results[0].url, 'https://ada:•••@h.example/x?api_key=•••&page=2&token=•••');
  assert.equal(j.results[0].request, undefined);
});

test('JUnit report: valid escaping, one suite per request, errors, failures and skips counted', () => {
  const xml = runReportJunit(run([
    record(),
    { ...record({ error: 'connect ECONNREFUSED', res: null, tests: [] }), iteration: 2, dataRow: 1 },
    { ...record({ tests: [] }), skipped: true, status: null },
  ], { iterations: 2 }));
  assert.match(xml, /^<\?xml version="1.0" encoding="utf-8"\?>\n<testsuites name="Shop &amp; Co" tests="4" failures="1" errors="1" skipped="1"/);
  assert.ok(xml.includes('<testsuite name="Orders / Create &lt;order&gt; (iteration 1)"'));
  assert.ok(xml.includes('(iteration 2, data row 1)'));
  assert.ok(xml.includes('<failure message="expected &quot;a&quot; &amp; got &lt;b&gt;">'));
  assert.ok(xml.includes('<error message="connect ECONNREFUSED">'));
  assert.ok(xml.includes('<skipped message="pm.execution.skipRequest()"/>'));
  assert.ok(!xml.includes('SECRET'));
  assert.ok(!/[\u0000-\u0008]/.test(runReportJunit(run([record({ tests: [{ name: 'a\u0001b', passed: true }] })]))));
});
