import { test } from 'node:test';
import assert from 'node:assert/strict';
import { fmtSize, fmtMs, bufToB64, b64ToBytes, utf8b64, escapeHtml, xmlText, parseCookies, isLocalHost, cx, smoothPath } from '../../js/util.js';

test('sizes and durations', () => {
  assert.deepEqual([fmtSize(0), fmtSize(1023), fmtSize(1024), fmtSize(1536), fmtSize(1048576 * 2.5)], ['0 B', '1023 B', '1.0 KB', '1.5 KB', '2.5 MB']);
  assert.deepEqual([fmtMs(999), fmtMs(1000), fmtMs(1234)], ['999 ms', '1.00 s', '1.23 s']);
});

test('base64 round trips bytes (including large buffers) and UTF-8 text', () => {
  const bytes = Uint8Array.from({ length: 70000 }, (_, i) => (i * 31) % 256);
  assert.deepEqual(b64ToBytes(bufToB64(bytes.buffer)), bytes);
  assert.equal(utf8b64('ä:€'), Buffer.from('ä:€').toString('base64'));
});

test('escaping for HTML and SVG text', () => {
  assert.equal(escapeHtml(`<a href="x">'&'</a>`), '&lt;a href=&quot;x&quot;&gt;&#39;&amp;&#39;&lt;/a&gt;');
  assert.equal(xmlText(null), '');
  assert.equal(xmlText('a<b & "c"'), 'a&lt;b &amp; &quot;c&quot;');
});

test('Set-Cookie headers become cookies with their attributes', () => {
  const cs = parseCookies([['Content-Type', 'x'], ['set-cookie', 'sid=a=b; Path=/; Domain=.ex.com; Max-Age=60; HttpOnly; SameSite=Lax'], ['Set-Cookie', 'flag']]);
  assert.deepEqual(cs, [
    { name: 'sid', value: 'a=b', flags: ['HttpOnly', 'SameSite=Lax'], path: '/', domain: '.ex.com', expires: 'in 60 s' },
    { name: 'flag', value: '', flags: [] },
  ]);
});

test('small helpers', () => {
  assert.ok(isLocalHost('localhost') && isLocalHost('127.0.0.1') && isLocalHost('[::1]') && !isLocalHost('127.0.0.2') && !isLocalHost('example.com'));
  assert.equal(cx('a', false, null, 'b', '', 'c'), 'a b c');
  assert.equal(smoothPath([], 0, 10), '');
  assert.equal(smoothPath([[0, 1], [2, 3]], 0, 10), 'M 0.0 1.0 L 2.0 3.0');
  assert.match(smoothPath([[0, 0], [5, 10], [10, 0]], 0, 8), /^M 0\.0 0\.0 C [\d. ]+ C [\d. ]+$/);
});

test('parseSse: named and unnamed events, multi-line data, comments and ids', async () => {
  const { parseSse } = await import('../../js/util.js');
  assert.deepEqual(parseSse(': hello\n\nevent: tick\ndata: {"n":1}\nid: 7\n\ndata: a\ndata: b\n\n'), [
    { event: 'tick', data: '{"n":1}', id: '7' }, { event: 'message', data: 'a\nb', id: '' }]);
  assert.deepEqual(parseSse('data: x\r\n\r\ndata: partial'), [{ event: 'message', data: 'x', id: '' }, { event: 'message', data: 'partial', id: '' }]);
});
