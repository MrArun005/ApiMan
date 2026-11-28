import { test } from 'node:test';
import assert from 'node:assert/strict';
import { coverage, datasetsFrom, requestFields, applyBind, caseVerdict, fieldKey, normKey, truthy } from '../../js/suites.js';
import { blankEd } from '../../js/model.js';

test('coverage matches requests to Robot endpoints by method and fixed path segments, whatever the host', () => {
  const req = (id, method, raw) => ({ id, request: { method, url: { raw } } });
  const col = { item: [
    req('a', 'GET', '{{baseUrl}}/orders/{{id}}'),
    req('b', 'POST', 'https://api.example.com/orders'),
    { id: 'f', item: [req('c', 'GET', '{{host}}:{{port}}/users/42/profile'), req('d', 'DELETE', '/orders/1')] },
    req('e', 'GET', '{{baseUrl}}/{{anything}}'),
    req('n', 'GET', ''),
  ] };
  const eps = [
    { method: 'get', path: '${BASE_URL}/orders/${ID}' },
    { method: 'POST', path: '/orders?x=1' },
    { method: 'GET', path: '/users/:id/profile' },
    { method: 'GET', path: '/x' }, // "/{{anything}}" is no evidence of the same API
  ];
  const { covered, total } = coverage(eps, col);
  assert.equal(total, 6);
  assert.deepEqual([...covered].sort(), ['a', 'b', 'c']);
});

test('datasetsFrom: CSV with any separator and quotes; JSON as rows, named lists, or one row', () => {
  assert.deepEqual(datasetsFrom('data/orders.csv', 'name;qty\n"Smith; Ada";2\n\n'), [{ name: 'orders', source: 'data/orders.csv', rows: [{ name: 'Smith; Ada', qty: '2' }] }]);
  assert.deepEqual(datasetsFrom('t.tsv', 'a\tb\n1\t2'), [{ name: 't', source: 't.tsv', rows: [{ a: '1', b: '2' }] }]);
  assert.deepEqual(datasetsFrom('x/rows.json', '[{"id":1,"o":{"a":1}},5]'), [{ name: 'rows', source: 'x/rows.json', rows: [{ id: '1', o: '{"a":1}' }] }]);
  assert.deepEqual(datasetsFrom('x/all.json', '{"Create order":[{"qty":1}],"note":"x","Empty":[]}'), [{ name: 'Create order', source: 'x/all.json › Create order', rows: [{ qty: '1' }] }]);
  assert.deepEqual(datasetsFrom('one.json', '{"user":"ada","n":2}'), [{ name: 'one', source: 'one.json', rows: [{ user: 'ada', n: '2' }] }]);
  assert.deepEqual(datasetsFrom('bad.json', '{nope'), []);
  assert.deepEqual(datasetsFrom('header-only.csv', 'a,b\n'), []);
  assert.deepEqual(datasetsFrom('notes.txt', 'a,b\n1,2'), []);
});

test('fieldKey and normKey match column names the way Robot matches variables', () => {
  assert.equal(normKey('Order_ID '), 'orderid');
  assert.equal(fieldKey('items[0].Unit Price'), 'items.0.unitprice');
  assert.ok(truthy(' Yes ') && truthy('x') && !truthy('no') && !truthy(''));
});

test('requestFields lists what data can fill: query, path, JSON body (nested) and form fields', () => {
  const ed = Object.assign(blankEd(), {
    url: '{{base}}/o/:orderId?Page%20Size=10&q#frag', pathVars: [{ key: 'orderId', value: '' }],
    body: { ...blankEd().body, mode: 'raw', raw: '{"customer":{"Name":"a"},"items":[{"qty":1}]}' },
  });
  const f = requestFields(ed).map((x) => `${x.kind}:${x.key}=${x.match}`);
  assert.deepEqual(f, ['query:Page Size=pagesize', 'query:q=q', 'path:orderId=orderid', 'body:customer=customer', 'body:customer.Name=customer.name',
    'body:items=items', 'body:items.0=items.0', 'body:items.0.qty=items.0.qty']);
  const form = Object.assign(blankEd(), { body: { ...blankEd().body, mode: 'urlencoded', urlencoded: [{ key: 'a' }, { key: 'b', disabled: true }] } });
  assert.deepEqual(requestFields(form).map((x) => x.key), ['a']);
});

test('applyBind fills fields in place, keeping each JSON value its type, never touching the host', () => {
  const ed = Object.assign(blankEd(), {
    url: 'https://{{host}}/o/:id?size=10&q=x#top', pathVars: [{ key: 'id', value: '' }],
    body: { ...blankEd().body, mode: 'raw', raw: '{"qty":1,"gift":false,"tags":["a"],"note":"n","none":null}' },
  });
  applyBind(ed, [
    { kind: 'query', key: 'size', value: '20 & up' },
    { kind: 'path', key: 'id', value: '7' },
    { kind: 'body', path: ['qty'], value: '3' },
    { kind: 'body', path: ['gift'], value: 'TRUE' },
    { kind: 'body', path: ['tags'], value: '["b","c"]' },
    { kind: 'body', path: ['note'], value: '42' },
    { kind: 'body', path: ['none'], value: 'null' },
    { kind: 'body', path: ['missing'], value: 'x' },
  ]);
  assert.equal(ed.url, 'https://{{host}}/o/:id?size=20%20%26%20up&q=x#top');
  assert.deepEqual(ed.pathVars, [{ key: 'id', value: '7' }]);
  assert.deepEqual(JSON.parse(ed.body.raw), { qty: 3, gift: true, tags: ['b', 'c'], note: '42', none: null });
  const keep = Object.assign(blankEd(), { body: { ...blankEd().body, mode: 'raw', raw: '{"qty":1}' } });
  applyBind(keep, [{ kind: 'body', path: ['qty'], value: 'many' }]);
  assert.deepEqual(JSON.parse(keep.body.raw), { qty: 'many' }); // not a number: kept as the text given
});

test('caseVerdict: errors fail, an expected status decides, then tests, then 4xx/5xx', () => {
  const res = (status, tests = []) => ({ res: { status, reason: status === 404 ? 'Not Found' : '' }, tests });
  assert.deepEqual(caseVerdict({ error: 'refused', tests: [] }, {}), { status: 'FAIL', message: 'refused' });
  assert.deepEqual(caseVerdict(res(404, [{ name: 't', passed: false }]), { expect: 404 }), { status: 'PASS', message: '' });
  assert.deepEqual(caseVerdict(res(200), { expect: 404 }), { status: 'FAIL', message: 'Expected status 404, got 200.' });
  assert.deepEqual(caseVerdict(res(200, [{ name: 'a', passed: false, error: 'bad' }, { name: 'b', passed: false }]), {}), { status: 'FAIL', message: 'a: bad (+1 more)' });
  assert.deepEqual(caseVerdict(res(404), {}), { status: 'FAIL', message: 'HTTP 404 Not Found' });
  assert.deepEqual(caseVerdict(res(404, [{ name: 'a', passed: true }]), {}), { status: 'PASS', message: '' });
});
