import { test } from 'node:test';
import assert from 'node:assert/strict';
import { GENERATORS, SECRET_HEADER } from '../../js/codegen.js';
import { parseCurl } from '../../js/curl.js';

const wire = (patch = {}) => ({ method: 'POST', url: 'https://api.example.com/v1/items?q=a%20b', headers: [['Content-Type', 'application/json'], ['X-Note', "it's \"quoted\" $HOME `cmd`"]], body: { kind: 'text', text: '{"name":"O\'Brien"}' }, ...patch });

test('every generator handles every body kind without throwing', () => {
  const bodies = [{ kind: 'none' }, { kind: 'text', text: 'x' }, { kind: 'formdata', fields: [{ key: 'a', value: '1' }, { key: 'f', file: { name: 'a.pdf' } }] }, { kind: 'file', file: { name: 'b.bin' } }];
  for (const [name, g] of Object.entries(GENERATORS)) for (const body of bodies) {
    const code = g.gen(wire({ body }));
    assert.equal(typeof code, 'string', name);
    assert.ok(code.includes('https://api.example.com/v1/items'), `${name} ${body.kind}`);
  }
});

test('cURL output reads back through the cURL importer unchanged (quotes, $ and backticks stay literal)', () => {
  const w = wire();
  const ed = parseCurl(GENERATORS.curl.gen(w));
  assert.equal(ed.method, 'POST');
  assert.equal(ed.url, w.url);
  assert.deepEqual(ed.headers.map((h) => [h.key, h.value]), w.headers);
  assert.deepEqual(JSON.parse(ed.body.raw), { name: "O'Brien" });
});

test('cURL form fields: text values use --form-string, so "@/etc/passwd" is never read as a file', () => {
  const code = GENERATORS.curl.gen(wire({ body: { kind: 'formdata', fields: [{ key: 'v', value: '@/etc/passwd' }, { key: 'up', file: { name: 'a.txt' } }] } }));
  assert.match(code, /--form-string 'v=@\/etc\/passwd'/);
  assert.match(code, /-F 'up=@a.txt'/);
  const ed = parseCurl(code);
  assert.deepEqual(ed.body.formdata.map((f) => [f.key, f.type]), [['v', 'text'], ['up', 'file']]);
});

test('HTTPie escapes : = @ and backslashes in names and values, and ends options with --', () => {
  const code = GENERATORS.httpie.gen(wire({ headers: [['X-A', 'a:b=c@d\\e']], body: { kind: 'formdata', fields: [{ key: 'k', value: '@/etc/passwd' }] } }));
  assert.match(code, /^http --form -- 'POST' /);
  assert.ok(code.includes("'X-A:a\\:b\\=c\\@d\\\\e'"), code);
  assert.ok(code.includes("'k=\\@/etc/passwd'"), code);
});

test('PowerShell doubles every kind of single quote', () => {
  const code = GENERATORS.powershell.gen(wire({ headers: [['X', 'a\'b‘c’d']], body: { kind: 'text', text: "it's" } }));
  assert.ok(code.includes("'X' = 'a''b‘‘c’’d'"), code);
  assert.ok(code.includes("-Body 'it''s'"), code);
});

test('Python uses the timeout it is given (60 s by default); multipart drops the Content-Type header', () => {
  assert.match(GENERATORS.python.gen(wire(), { timeout: '15' }), /timeout=15\)/);
  assert.match(GENERATORS.python.gen(wire()), /timeout=60\)/);
  assert.match(GENERATORS.python.gen(wire(), { timeout: 'x' }), /timeout=60\)/);
  const mp = GENERATORS.python.gen(wire({ headers: [['Content-Type', 'multipart/form-data'], ['X', '1']], body: { kind: 'formdata', fields: [{ key: 'a', value: '1' }] } }));
  assert.ok(!/Content-Type/.test(mp) && /"X": "1"/.test(mp), mp);
});

test('fetch never puts a body on a GET (fetch would throw); strings are JSON-escaped', () => {
  const get = GENERATORS.fetch.gen(wire({ method: 'GET' }));
  assert.ok(!/\bbody:/.test(get) && /can't send a body with GET/.test(get), get);
  assert.ok(GENERATORS.fetch.gen(wire()).includes('body: "{\\"name\\":\\"O\'Brien\\"}"'));
});

test('Java leaves out headers HttpClient refuses to set', () => {
  const code = GENERATORS.java.gen(wire({ headers: [['Host', 'h'], ['Content-Length', '3'], ['Connection', 'close'], ['X-Ok', '1']] }));
  assert.ok(!/"Host"|"Content-Length"|"Connection"/.test(code) && /\.header\("X-Ok", "1"\)/.test(code), code);
});

test('SECRET_HEADER catches the headers Generate code masks', () => {
  for (const h of ['Authorization', 'cookie', 'X-API-Key', 'x-auth-token', 'X-Session-Id', 'my-secret', 'X-Password']) assert.ok(SECRET_HEADER.test(h), h);
  for (const h of ['Content-Type', 'Accept', 'X-Request-Id']) assert.ok(!SECRET_HEADER.test(h), h);
});
