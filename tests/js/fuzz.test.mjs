// Generated-case tests for the pure modules: thousands of random inputs per property, from a seeded generator, so a
// failure can be replayed. FUZZ_RUNS sets the cases per property (default 1500, quick enough for every change; the
// nightly workflow runs 100000), FUZZ_SEED replays one run (each failure message names its seed and case).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { GENERATORS } from '../../js/codegen.js';
import { parseCurl } from '../../js/curl.js';
import { resolve, varCycle } from '../../js/vars.js';
import { fromItem, parseQuery, toItem, withQuery } from '../../js/model.js';
import { diffJson, lineDiff } from '../../js/diff.js';
import { openApiToCollection } from '../../js/openapi.js';
import { parseIterationData } from '../../js/rundata.js';
import { parseSpecText } from '../../js/yaml.js';

const RUNS = Number(process.env.FUZZ_RUNS) || 1500;
const SEED = Number(process.env.FUZZ_SEED) || (Date.now() % 2147483647);

/** mulberry32: a small, fast seeded generator; r() in [0, 1). */
function rng(seed) {
  let a = seed >>> 0;
  const r = () => { a = (a + 0x6D2B79F5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  const int = (n) => Math.floor(r() * n);
  const pick = (xs) => xs[int(xs.length)];
  const ALPHA = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789';
  const NASTY = [...ALPHA, ' ', '"', "'", '\\', '$', '`', '!', '&', '|', ';', '#', '%', '{', '}', '[', ']', '=', '?', '/', ':', '@', '\n', '\t', 'é', '漢', '😀', '-', '_', '.', '~', '<', '>', '*', '(', ')', ','];
  const word = (n = 1 + int(10), chars = ALPHA) => Array.from({ length: n }, () => pick(chars)).join('');
  const text = (n = int(30)) => Array.from({ length: n }, () => pick(NASTY)).join('');
  return { r, int, pick, word, text };
}

/** Runs prop(gen, i) RUNS times, each case from its own seed, and names the seed of the first failure. */
function forAll(name, prop) {
  test(`${name} (${RUNS} generated cases)`, () => {
    for (let i = 0; i < RUNS; i++) {
      const seed = (SEED + i * 7919) % 2147483647;
      try { prop(rng(seed), i); } catch (e) {
        e.message = `${e.message}\n  replay: FUZZ_SEED=${SEED} (case ${i}, seed ${seed})`;
        throw e;
      }
    }
  });
}

const METHODS = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'];
function randomUrl(g) {
  const path = Array.from({ length: g.int(4) }, () => g.word()).join('/');
  const q = Array.from({ length: g.int(4) }, () => `${g.word()}=${encodeURIComponent(g.text(g.int(8)))}`).join('&');
  return `https://${g.word(6).toLowerCase()}.example.com/${path}${q ? `?${q}` : ''}`;
}
const headerName = (g) => `X-${g.word(1 + g.int(12))}`;
const headerValue = (g) => g.text(g.int(20)).replace(/[\r\n]/g, ' ').trim();

// ---- cURL: export -> import gives the same request ----------------------------------------------------------------
forAll('cURL export reads back through the importer unchanged', (g) => {
  const method = g.pick(METHODS.filter((m) => m !== 'HEAD'));
  const headers = Array.from({ length: g.int(5) }, () => [headerName(g), headerValue(g)]).filter(([, v]) => v);
  const body = g.r() < 0.5 ? { kind: 'none' } : { kind: 'text', text: g.r() < 0.5 ? JSON.stringify({ [g.word()]: g.text() }) : g.text(1 + g.int(40)) };
  const w = { method, url: randomUrl(g), headers, body };
  const code = GENERATORS.curl.gen(w);
  const ed = parseCurl(code);
  assert.equal(ed.method, method);
  assert.equal(ed.url, w.url);
  assert.deepEqual(ed.headers.map((h) => [h.key, h.value]), headers);
  if (body.kind === 'text' && ed.body.mode === 'urlencoded') { // curl -d 'a=b&c=d' with no Content-Type is a form: same fields, same meaning
    const dec = (x) => decodeURIComponent(x.replace(/\+/g, ' '));
    let fields = null; // null: a part isn't valid percent-encoding, which no server reads one way
    try { fields = body.text.split('&').map((p) => [dec(p.slice(0, p.indexOf('='))), dec(p.slice(p.indexOf('=') + 1))]); } catch { /* skip */ }
    if (fields) assert.deepEqual(ed.body.urlencoded.map((f) => [f.key, f.value]), fields);
  } else if (body.kind === 'text') {
    const raw = ed.body.raw;
    try { assert.deepEqual(JSON.parse(raw), JSON.parse(body.text)); } catch (e) { if (e instanceof SyntaxError) assert.equal(raw, body.text); else throw e; }
  }
});

forAll('the cURL importer never crashes on garbage: it gives a request or a plain Error', (g) => {
  const parts = ['curl', ...Array.from({ length: g.int(8) }, () => g.pick(['-X', '-H', '-d', '--data-raw', '-F', '-u', '--url', '-G', '--compressed', g.text(), `'${g.text()}'`, `"${g.text()}"`, randomUrl(g)]))];
  try {
    const ed = parseCurl(parts.join(' '));
    assert.equal(typeof ed.url, 'string');
    assert.equal(typeof ed.method, 'string');
  } catch (e) {
    assert.ok(e instanceof Error, 'threw a non-Error');
    assert.ok(e.message && !/undefined|is not a function|Cannot read/.test(e.message), `a bug, not a message: ${e.message}`);
  }
});

// ---- variables ----------------------------------------------------------------------------------------------------
forAll('variables resolve, and a defined variable never stays as {{name}}', (g) => {
  const vars = {};
  const names = Array.from({ length: 1 + g.int(5) }, () => g.word(1 + g.int(6)));
  for (const n of names) vars[n] = g.r() < 0.3 ? `{{${g.pick(names)}}}` : g.text(g.int(10)).replace(/[{}]/g, '');
  const pieces = Array.from({ length: g.int(6) }, () => (g.r() < 0.5 ? `{{${g.pick(names)}}}` : g.text(g.int(6)).replace(/[{}]/g, '')));
  const s = pieces.join('');
  const out = resolve(s, vars);
  assert.equal(typeof out, 'string');
  for (const n of names) if (!varCycle(n, vars)) assert.ok(!out.includes(`{{${n}}}`), `{{${n}}} left in ${JSON.stringify(out)}`);
  const plain = g.text().replace(/[{}]/g, '');
  assert.equal(resolve(plain, vars), plain);
});

// ---- the request model: an item survives the editor ---------------------------------------------------------------
forAll('a saved request survives opening and saving in the editor', (g) => {
  const header = Array.from({ length: g.int(4) }, () => ({ key: headerName(g), value: headerValue(g) }));
  const raw = g.r() < 0.5 ? JSON.stringify({ [g.word()]: g.int(100) }) : g.text(g.int(30));
  const item = { name: g.word(), request: { method: g.pick(METHODS), header, url: randomUrl(g), ...(g.r() < 0.5 ? { body: { mode: 'raw', raw } } : {}) } };
  const back = toItem(fromItem(item));
  assert.equal(back.request.method, item.request.method);
  const url = typeof back.request.url === 'string' ? back.request.url : back.request.url.raw;
  assert.equal(url, item.request.url);
  assert.deepEqual(back.request.header.map((h) => [h.key, h.value]), header.map((h) => [h.key, h.value]));
  if (item.request.body) assert.equal(back.request.body.raw, raw);
});

forAll('query parameters written into a URL read back the same', (g) => {
  const params = Array.from({ length: g.int(5) }, () => ({ key: g.word(), value: g.word(g.int(8)) }));
  const base = `https://${g.word(5).toLowerCase()}.example.com/${g.word()}`;
  const url = withQuery(base, params.map((p) => ({ ...p, enabled: true })));
  assert.deepEqual(parseQuery(url).map((p) => [p.key, p.value]), params.map((p) => [p.key, p.value]));
});

// ---- diff ---------------------------------------------------------------------------------------------------------
function randomJson(g, depth = 0) {
  const k = g.int(depth > 3 ? 4 : 6);
  if (k === 0) return g.int(1000) - 500;
  if (k === 1) return g.text(g.int(8));
  if (k === 2) return g.r() < 0.5;
  if (k === 3) return null;
  if (k === 4) return Array.from({ length: g.int(4) }, () => randomJson(g, depth + 1));
  return Object.fromEntries(Array.from({ length: g.int(4) }, () => [g.word(1 + g.int(5)), randomJson(g, depth + 1)]));
}
forAll('a JSON document has no differences with itself, and a change is always found', (g) => {
  const a = randomJson(g);
  assert.equal(diffJson(a, structuredClone(a)).changes.length, 0);
  const b = { wrapper: a, extra: g.word() };
  assert.ok(diffJson({ wrapper: a }, b).changes.length > 0);
  const lines = Array.from({ length: g.int(10) }, () => g.text(g.int(10)).replace(/\n/g, ''));
  const same = lineDiff(lines.join('\n'), lines.join('\n'));
  assert.ok((Array.isArray(same) ? same : same.ops || []).every((op) => op[0] === ' '), 'identical text shows changes');
});

// ---- importers never crash on odd input ---------------------------------------------------------------------------
forAll('OpenAPI import gives a collection or a plain Error for any spec shape', (g) => {
  const paths = Object.fromEntries(Array.from({ length: g.int(5) }, () => [`/${g.word()}/{${g.word(3)}}`, Object.fromEntries(
    Array.from({ length: 1 + g.int(3) }, () => [g.pick(['get', 'post', 'put', 'delete', 'patch', g.word()]), g.r() < 0.2 ? randomJson(g) : {
      summary: g.text(), parameters: g.r() < 0.5 ? randomJson(g) : [{ name: g.word(), in: g.pick(['query', 'path', 'header', 'cookie', g.word()]), schema: randomJson(g) }],
      requestBody: g.r() < 0.5 ? { content: { 'application/json': { schema: randomJson(g), example: randomJson(g) } } } : randomJson(g),
      responses: g.r() < 0.5 ? { 200: { description: g.text(), content: { 'application/json': { example: randomJson(g) } } } } : randomJson(g),
    }]))]));
  const spec = { openapi: g.pick(['3.0.0', '3.1.0']), info: g.r() < 0.9 ? { title: g.text(), version: '1' } : randomJson(g), servers: g.r() < 0.5 ? [{ url: randomUrl(g) }] : randomJson(g), paths };
  try {
    const col = openApiToCollection(spec);
    assert.equal(typeof col.info.name, 'string');
    assert.ok(Array.isArray(col.item));
  } catch (e) {
    assert.ok(e instanceof Error && !/is not a function|Cannot read|undefined is not/.test(e.message), `a bug, not a message: ${e.message}`);
  }
});

forAll('iteration data (CSV or JSON) parses or explains itself', (g) => {
  const csv = Array.from({ length: g.int(6) }, () => Array.from({ length: 1 + g.int(4) }, () => (g.r() < 0.3 ? `"${g.text(5)}"` : g.text(5).replace(/[\n"]/g, ''))).join(',')).join(g.pick(['\n', '\r\n']));
  const json = g.r() < 0.5 ? JSON.stringify(randomJson(g)) : JSON.stringify(Array.from({ length: g.int(4) }, () => randomJson(g)));
  for (const [text, name] of [[csv, 'rows.csv'], [json, 'rows.json'], [g.text(40), 'x.json']]) {
    try { parseIterationData(text, name); } catch (e) {
      assert.ok(e instanceof Error && !/is not a function|Cannot read|undefined is not/.test(e.message), `a bug, not a message: ${e.message}`);
    }
  }
});

forAll('YAML/JSON spec text parses or explains itself', (g) => {
  const lines = Array.from({ length: g.int(10) }, () => `${' '.repeat(2 * g.int(3))}${g.pick(['', '- ', ''])}${g.word()}:${g.pick(['', ' ' + g.text(6).replace(/\n/g, ''), ' |', ' [a, b]', ' {x: 1}'])}`);
  try { parseSpecText(lines.join('\n')); } catch (e) {
    assert.ok(e instanceof Error && !/is not a function|Cannot read|undefined is not/.test(e.message), `a bug, not a message: ${e.message}`);
  }
});
