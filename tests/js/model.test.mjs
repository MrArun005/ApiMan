import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  fromItem, toItem, authIn, authOut, parseQuery, withQuery, syncPathVars, applyPathVars, ensureIds, locate, eachRequest,
  countRequests, edForStorage, blankEd,
} from '../../js/model.js';

const postmanItem = () => ({
  id: 'r1', name: 'Create order',
  request: {
    method: 'post',
    header: [{ key: 'X-Trace', value: '1' }, { key: 'X-Off', value: 'x', disabled: true }],
    url: {
      raw: '{{baseUrl}}/orders/:orderId?expand=items&debug',
      host: ['{{baseUrl}}'], path: ['orders', ':orderId'],
      query: [{ key: 'expand', value: 'items', description: 'what to expand' }, { key: 'debug', value: null }, { key: 'old', value: '1', disabled: true }],
      variable: [{ key: 'orderId', value: '42', description: 'the order' }],
    },
    auth: { type: 'bearer', bearer: [{ key: 'token', value: '{{token}}', type: 'string' }] },
    body: { mode: 'raw', raw: '{"qty": 2}', options: { raw: { language: 'json' } } },
    description: 'Makes an order',
  },
  event: [
    { listen: 'prerequest', script: { exec: ['pm.variables.set("a", 1);'] } },
    { listen: 'test', script: { exec: ['pm.test("ok", () => {});', ''] } },
    { listen: 'other', script: { exec: ['keep me'] } },
  ],
  response: [{ name: 'saved example' }],
  protocolProfileBehavior: { disableBodyPruning: true },
});

test('fromItem reads a Postman v2.1 item into the editor model', () => {
  const ed = fromItem(postmanItem());
  assert.equal(ed.method, 'POST');
  assert.equal(ed.url, '{{baseUrl}}/orders/:orderId?expand=items&debug');
  assert.deepEqual(ed.params.map((p) => [p.key, p.value, p.disabled, p.description]),
    [['expand', 'items', false, 'what to expand'], ['debug', '', false, undefined], ['old', '1', true, undefined]]);
  assert.deepEqual(ed.pathVars, [{ key: 'orderId', value: '42', description: 'the order' }]);
  assert.deepEqual(ed.headers.map((h) => [h.key, h.disabled]), [['X-Trace', false], ['X-Off', true]]);
  assert.deepEqual(ed.auth, { type: 'bearer', token: '{{token}}' });
  assert.deepEqual([ed.body.mode, ed.body.lang, ed.body.raw], ['raw', 'json', '{"qty": 2}']);
  assert.equal(ed.pre, 'pm.variables.set("a", 1);');
  assert.equal(ed.test, 'pm.test("ok", () => {});\n');
  assert.equal(ed.docs, 'Makes an order');
});

test('toItem(fromItem(x)) keeps what ApiMan does not edit and round-trips what it does', () => {
  const orig = postmanItem();
  const out = toItem(fromItem(orig), orig);
  assert.equal(out.id, 'r1');
  assert.deepEqual(out.response, [{ name: 'saved example' }]);
  assert.deepEqual(out.protocolProfileBehavior, { disableBodyPruning: true });
  assert.equal(out.request.method, 'POST');
  assert.deepEqual(out.request.url.host, ['{{baseUrl}}']);
  assert.deepEqual(out.request.url.path, ['orders', ':orderId']);
  assert.deepEqual(out.request.url.query, [{ key: 'expand', value: 'items', description: 'what to expand' }, { key: 'debug', value: '' }, { key: 'old', value: '1', disabled: true }]);
  assert.deepEqual(out.request.url.variable, [{ key: 'orderId', value: '42', description: 'the order' }]);
  assert.deepEqual(out.request.header, [{ key: 'X-Trace', value: '1' }, { key: 'X-Off', value: 'x', disabled: true }]);
  assert.deepEqual(out.event.map((e) => e.listen), ['other', 'prerequest', 'test']); // unknown events kept, first
  // and again: a second round trip changes nothing
  assert.deepEqual(toItem(fromItem(out), out), out);
});

test('untrusted method names fall back to GET; a string request is a GET of that URL', () => {
  assert.equal(fromItem({ request: { method: 'GET; rm -rf ~', url: 'x' } }).method, 'GET');
  const ed = fromItem({ name: 7, request: 'https://h.example/a?b=1' });
  assert.deepEqual([ed.name, ed.method, ed.url, ed.params.length], ['7', 'GET', 'https://h.example/a?b=1', 1]);
});

test('URL objects without raw are assembled', () => {
  const ed = fromItem({ request: { url: { protocol: 'https', host: ['api', 'example', 'com'], port: '8443', path: ['v1', 'x'], query: [{ key: 'a', value: '1' }, { key: 'b', value: '2', disabled: true }] } } });
  assert.equal(ed.url, 'https://api.example.com:8443/v1/x?a=1');
  assert.deepEqual(ed.params.map((p) => [p.key, p.disabled]), [['a', false], ['b', true]]);
});

test('auth round trip, including OAuth 2.0 keys ApiMan does not edit', () => {
  for (const a of [
    { type: 'basic', basic: [{ key: 'username', value: 'u' }, { key: 'password', value: 'p' }] },
    { type: 'apikey', apikey: { key: 'X-Key', value: 'v', in: 'query' } },
    { type: 'noauth' },
  ]) {
    const m = authIn(a);
    assert.deepEqual(authIn(authOut(m)), m, a.type);
  }
  assert.deepEqual(authIn(undefined), { type: 'inherit' });
  assert.equal(authOut({ type: 'inherit' }), undefined);
  const raw = { type: 'oauth2', oauth2: [{ key: 'grant_type', value: 'client_credentials' }, { key: 'accessTokenUrl', value: 'https://t' }, { key: 'clientId', value: 'c' }, { key: 'tokenName', value: 'mine' }] };
  const m = authIn(raw);
  assert.deepEqual([m.grant, m.tokenUrl, m.clientId, m.clientAuth, m.headerPrefix], ['client_credentials', 'https://t', 'c', 'header', 'Bearer']);
  const back = authOut(m).oauth2;
  assert.equal(back.find((e) => e.key === 'tokenName').value, 'mine');
  assert.equal(back.find((e) => e.key === 'grant_type').value, 'client_credentials');
  assert.deepEqual(authIn({ type: 'hawk', hawk: [] }), { type: 'unsupported', raw: { type: 'hawk', hawk: [] } });
});

test('query string parsing and rebuilding keeps "a=" apart from "a", and the #fragment', () => {
  const ps = parseQuery('https://h/x?a=&b&c=1=2#frag?no');
  assert.deepEqual(ps.map((p) => [p.key, p.value, p.keepEq]), [['a', '', true], ['b', '', false], ['c', '1=2', true]]);
  assert.equal(withQuery('https://h/x?old=1#frag', ps), 'https://h/x?a=&b&c=1=2#frag');
  assert.equal(withQuery('https://h/x?old=1', [{ key: 'z', value: '1', disabled: true }]), 'https://h/x');
});

test('path variables: :name segments only, never the :port; values are URL-encoded', () => {
  assert.deepEqual(syncPathVars('http://h:8080/users/:id/posts/:postId?x=:no', [{ key: 'id', value: '7' }]),
    [{ key: 'id', value: '7' }, { key: 'postId', value: '' }]);
  const r = (s) => s.replace('{{v}}', 'a/b c');
  assert.equal(applyPathVars('http://h:8080/u/:id/:other?q=:id', [{ key: 'id', value: '{{v}}' }, { key: 'other', value: '' }], r),
    'http://h:8080/u/a%2Fb%20c/:other?q=:id');
  assert.equal(applyPathVars('{{base}}/u/:id', [{ key: 'id', value: '1' }], (s) => s), '{{base}}/u/1');
});

test('ensureIds repairs hand-edited trees: garbage dropped, missing and duplicate ids replaced', () => {
  const items = [{ id: 'a', name: 1 }, null, { id: 'a' }, { item: [{ id: 'a' }, 'junk', { id: 'b' }] }];
  assert.equal(ensureIds(items), true);
  const ids = [];
  eachRequest(items, (it) => ids.push(it.id), [], (fs) => fs.forEach((f) => ids.push(f.id)));
  assert.equal(new Set(ids).size, ids.length);
  assert.equal(items.length, 3);
  assert.equal(items[0].id, 'a');
  assert.equal(items[0].name, '1');
  assert.equal(items[2].item.length, 2);
  assert.equal(ensureIds(items), false); // already clean
});

test('locate and eachRequest walk folders with their parents', () => {
  const col = { item: [{ id: 'f', name: 'F', item: [{ id: 'g', name: 'G', item: [{ id: 'r', name: 'R' }] }] }, { id: 's', name: 'S' }] };
  const hit = locate(col, 'r');
  assert.deepEqual(hit.parents.map((p) => p.id), ['f', 'g']);
  assert.equal(hit.index, 0);
  assert.equal(locate(col, 'nope'), null);
  const seen = [];
  eachRequest(col.item, (it, parents) => seen.push(`${parents.map((p) => p.name).join('/')}:${it.name}`));
  assert.deepEqual(seen, ['F/G:R', ':S']);
  assert.equal(countRequests(col.item), 2);
});

test('edForStorage drops File objects but keeps everything else', () => {
  const ed = blankEd();
  ed.body.fileObj = { name: 'f' };
  ed.body.formdata = [{ key: 'k', type: 'file', file: { name: 'x' } }];
  const s = edForStorage(ed);
  assert.equal(s.body.fileObj, null);
  assert.equal(s.body.formdata[0].file, null);
  assert.equal(s.body.formdata[0].key, 'k');
});
