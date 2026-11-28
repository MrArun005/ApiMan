import { test } from 'node:test';
import assert from 'node:assert/strict';
import { compareOuts, diffCount } from '../../js/diff.js';

const out = (body, extra = {}) => ({ res: { status: 200, timeMs: 10, size: body.length, headers: [], body, ...extra } });
const cmp = (a, b, ignore = '') => compareOuts(typeof a === 'string' ? out(a) : a, typeof b === 'string' ? out(b) : b, ignore);
const changes = (r) => r.body.changes.map((c) => `${c.type} ${c.path}`);

test('JSON is compared by field: key order and formatting are not changes', () => {
  const r = cmp('{"a":1,"b":{"c":[1,2]}}', '{\n  "b": {"c": [1, 2]},\n  "a": 1\n}');
  assert.equal(r.body.kind, 'json');
  assert.deepEqual(r.body.changes, []);
  assert.equal(diffCount(r), 0);
});

test('added, removed, changed and type-changed fields, with readable paths', () => {
  const r = cmp('{"a":1,"gone":true,"n":{"x":"1"},"weird key":1,"arr":[1,2,3]}', '{"a":2,"new":null,"n":{"x":1},"weird key":2,"arr":[1,2]}');
  assert.deepEqual(changes(r), ['changed a', 'removed gone', 'changed n.x', 'changed ["weird key"]', 'removed arr[2]', 'added new']);
  assert.equal(diffCount(r), 6);
});

test('arrays of objects with a unique id are matched by id, so a reorder is one note, not every item', () => {
  const a = JSON.stringify([{ id: 1, v: 'a' }, { id: 2, v: 'b' }, { id: 3, v: 'c' }]);
  const reordered = JSON.stringify([{ id: 3, v: 'c' }, { id: 1, v: 'a' }, { id: 2, v: 'b' }]);
  assert.deepEqual(cmp(a, reordered).body.changes, [{ type: 'changed', path: '(root)', note: 'same items, different order' }]);
  const edited = JSON.stringify([{ id: 2, v: 'B' }, { id: 4, v: 'd' }, { id: 1, v: 'a' }]);
  assert.deepEqual(changes(cmp(a, edited)), ['changed [id=2].v', 'removed [id=3]', 'added [id=4]']);
});

test('ignore list: bare names anywhere, paths with * and [*] including everything under them', () => {
  const a = '{"updatedAt":1,"meta":{"t":1,"deep":{"x":1}},"items":[{"etag":"a","v":1},{"etag":"b","v":2}],"keep":1}';
  const b = '{"updatedAt":2,"meta":{"t":2,"deep":{"x":2}},"items":[{"etag":"c","v":1},{"etag":"d","v":3}],"keep":1}';
  const r = cmp(a, b, 'updatedAt, meta.*\nitems[*].etag');
  assert.deepEqual(changes(r), ['changed items[1].v']);
  assert.equal(r.body.ignored, 5); // updatedAt, meta.t, meta.deep, two etags
  // the Lines view hides the same fields
  const lines = r.body.lines().ops.filter(([op]) => op !== ' ').map(([op, l]) => op + l.trim());
  assert.deepEqual(lines, ['-"v": 2', '+"v": 3']);
});

test('headers: volatile ones (Date, ETag…) are hidden, case and repeats are folded', () => {
  const a = out('x', { headers: [['Date', '1'], ['X-Ver', '1'], ['Vary', 'a'], ['vary', 'b']] });
  const b = out('x', { headers: [['date', '2'], ['x-ver', '2'], ['VARY', 'a, b'], ['X-New', 'y']] });
  const r = cmp(a, b);
  assert.deepEqual(r.headers, [{ name: 'x-ver', type: 'changed', before: '1', after: '2' }, { name: 'x-new', type: 'added', before: undefined, after: 'y' }]);
  assert.equal(r.hiddenHeaders, 1);
});

test('text bodies get a line diff; binary and huge bodies only say same or not', () => {
  const t = cmp('a\nb\nc\nd', 'a\nB\nc\nd\ne');
  assert.equal(t.body.kind, 'text');
  assert.deepEqual(t.body.lines().ops, [[' ', 'a'], ['-', 'b'], ['+', 'B'], [' ', 'c'], [' ', 'd'], ['+', 'e']]);
  assert.equal(t.body.count, 3);
  const bin = cmp(out('', { binary: true, bodyBase64: 'AA==', size: 1 }), out('', { binary: true, bodyBase64: 'AA==', size: 1 }));
  assert.deepEqual(bin.body, { kind: 'binary', same: true });
  const big = 'x'.repeat(2_000_001);
  assert.deepEqual(cmp(big, big + 'y').body, { kind: 'large', same: false });
  const r = compareOuts(out('1'), { res: { ...out('1').res, status: 500 } }, '');
  assert.equal(diffCount(r), 1);
});
