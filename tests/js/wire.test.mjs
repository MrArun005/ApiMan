import { test } from 'node:test';
import assert from 'node:assert/strict';
import { buildWire, requestSnapshot, originOf } from '../../js/wire.js';
import { blankEd } from '../../js/model.js';

const edWith = (patch) => Object.assign(blankEd(), patch);
const build = (ed, vars = {}, auth = { type: 'inherit' }) => buildWire(ed, requestSnapshot(ed), vars, { auth });
const hdr = (w, k) => w.headers.filter(([n]) => n.toLowerCase() === k.toLowerCase()).map(([, v]) => v);

test('variables, path variables and a scheme-less URL', () => {
  const ed = edWith({ method: 'GET', url: '{{host}}/users/:id?x={{x}}', pathVars: [{ key: 'id', value: '{{id}}' }], headers: [{ key: 'X-A', value: '{{x}}' }, { key: 'X-Off', value: '1', disabled: true }] });
  const { wire, shown, error } = build(ed, { host: 'api.example.com', id: 'a b', x: '1' });
  assert.equal(error, undefined);
  assert.equal(wire.url, 'http://api.example.com/users/a%20b?x=1');
  assert.deepEqual(wire.headers, [['X-A', '1']]);
  assert.deepEqual(shown.headers, [['X-A', '1']]);
});

test('auth is added unless the request already sets the header; secrets stay out of what scripts see', () => {
  const ed = edWith({ url: 'https://h.example/x' });
  const b = build(ed, { t: 'tok' }, { type: 'bearer', token: '{{t}}' });
  assert.deepEqual(hdr(b.wire, 'authorization'), ['Bearer tok']);
  assert.deepEqual(b.shown.headers, []);
  const basic = build(ed, {}, { type: 'basic', username: 'ädä', password: 'p:w' });
  assert.deepEqual(hdr(basic.wire, 'authorization'), ['Basic ' + Buffer.from('ädä:p:w').toString('base64')]);
  const own = build(edWith({ url: 'https://h.example/x', headers: [{ key: 'authorization', value: 'Custom' }] }), {}, { type: 'bearer', token: 't' });
  assert.deepEqual(hdr(own.wire, 'authorization'), ['Custom']);
  const q = build(ed, {}, { type: 'apikey', key: 'api_key', value: 's e', in: 'query' });
  assert.equal(q.wire.url, 'https://h.example/x?api_key=s+e');
  const oauth = build(ed, {}, { type: 'oauth2', headerPrefix: '', _token: { accessToken: 'AT' } });
  assert.deepEqual(hdr(oauth.wire, 'authorization'), ['AT']);
});

test('only the last Host header is kept, so checks and sending agree', () => {
  const ed = edWith({ url: 'https://h.example', headers: [{ key: 'Host', value: 'a' }, { key: 'X', value: '1' }, { key: 'host ', value: 'b' }] });
  assert.deepEqual(build(ed).wire.headers, [['X', '1'], ['host', 'b']]);
});

test('bodies: raw sets a Content-Type by language, urlencoded encodes, graphql wraps, files are required', () => {
  const raw = build(edWith({ method: 'POST', url: 'h.example', body: { ...blankEd().body, mode: 'raw', lang: 'xml', raw: '<a>{{v}}</a>' } }), { v: 1 });
  assert.deepEqual(raw.wire.body, { kind: 'text', text: '<a>1</a>' });
  assert.deepEqual(hdr(raw.wire, 'content-type'), ['application/xml']);
  const form = build(edWith({ method: 'POST', url: 'h.example', body: { ...blankEd().body, mode: 'urlencoded', urlencoded: [{ key: 'a', value: 'x y&z' }, { key: 'off', value: '1', disabled: true }] } }));
  assert.equal(form.wire.body.text, 'a=x+y%26z');
  const gql = build(edWith({ method: 'POST', url: 'h.example', body: { ...blankEd().body, mode: 'graphql', gqlQuery: '{ me }', gqlVars: '{"n": {{n}}}' } }), { n: '3' });
  assert.deepEqual(JSON.parse(gql.wire.body.text), { query: '{ me }', variables: { n: 3 } });
  assert.match(build(edWith({ method: 'POST', url: 'h.example', body: { ...blankEd().body, mode: 'graphql', gqlVars: '{bad' } })).error, /GraphQL variables aren't valid JSON/);
  assert.match(build(edWith({ method: 'POST', url: 'h.example', body: { ...blankEd().body, mode: 'file' } })).error, /Choose a file/);
  assert.match(build(edWith({ method: 'POST', url: 'h.example', body: { ...blankEd().body, mode: 'formdata', formdata: [{ key: 'f', type: 'file', file: null }] } })).error, /Choose a file for form field "f"/);
});

test('errors: no URL, bad method, unresolved or looping variables (also in auth), invalid URL', () => {
  assert.equal(build(edWith({ url: '  ' })).error, 'Enter a URL.');
  assert.equal(build(edWith({ method: 'get it', url: 'h.example' })).error, '"get it" isn\'t a valid HTTP method.');
  assert.match(build(edWith({ url: '{{nope}}/x' })).error, /Unknown variable {{nope}}/);
  assert.match(build(edWith({ url: 'h.example' }), {}, { type: 'bearer', token: '{{secret}}' }).error, /Unknown variable {{secret}}/);
  assert.match(build(edWith({ url: '{{a}}' }), { a: '{{b}}', b: '{{a}}' }).error, /refers to itself/);
  assert.match(build(edWith({ url: 'http://exa mple.com' })).error, /isn't a valid URL/);
});

test('originOf: scheme://host:port, http by default, null when it is not a URL', () => {
  assert.equal(originOf('https://h.example:8443/x?y'), 'https://h.example:8443');
  assert.equal(originOf(' h.example/x '), 'http://h.example');
  assert.equal(originOf('http://exa mple'), null);
});
