import { test } from 'node:test';
import assert from 'node:assert/strict';
import { parseCurl } from '../../js/curl.js';

const header = (ed, k) => ed.headers.find((h) => h.key.toLowerCase() === k.toLowerCase())?.value;

test('method, URL, headers and a JSON body (pretty-printed, POST implied by data)', () => {
  const ed = parseCurl(`curl 'https://api.example.com/v1/users?page=2&q=a%20b' -H 'Authorization: Bearer abc' -H "Content-Type: application/json" --data-raw '{"name":"Ada","tags":["x"]}'`);
  assert.equal(ed.method, 'POST');
  assert.equal(ed.url, 'https://api.example.com/v1/users?page=2&q=a%20b');
  assert.deepEqual(ed.params.map((p) => [p.key, p.value]), [['page', '2'], ['q', 'a%20b']]);
  assert.equal(header(ed, 'authorization'), 'Bearer abc');
  assert.equal(ed.body.mode, 'raw');
  assert.equal(ed.body.lang, 'json');
  assert.deepEqual(JSON.parse(ed.body.raw), { name: 'Ada', tags: ['x'] });
  assert.equal(ed.name, 'POST /v1/users');
});

test('shell quoting: single quotes, double quotes with escapes, backslash-newline continuations', () => {
  const ed = parseCurl(`curl -X PUT \\\n  "https://h.example/a" \\\n  -H "X-Quote: say \\"hi\\"" \\\n  -H 'X-Single: it'"'"'s'`);
  assert.equal(ed.method, 'PUT');
  assert.equal(ed.url, 'https://h.example/a');
  assert.equal(header(ed, 'x-quote'), 'say "hi"');
  assert.equal(header(ed, 'x-single'), "it's");
});

test('form-urlencoded data becomes key/value rows and drops the redundant Content-Type', () => {
  const ed = parseCurl(`curl https://h.example/login -d 'user=ada%40x.com&pass=a+b' -H 'Content-Type: application/x-www-form-urlencoded'`);
  assert.equal(ed.body.mode, 'urlencoded');
  assert.deepEqual(ed.body.urlencoded.map((r) => [r.key, r.value]), [['user', 'ada@x.com'], ['pass', 'a b']]);
  assert.equal(header(ed, 'content-type'), undefined);
});

test('-F builds multipart fields; @file is a file field, --form-string never reads a file', () => {
  const ed = parseCurl(`curl https://h.example/up -F 'name=Ada' -F 'doc=@/tmp/a.pdf;type=application/pdf' --form-string 'raw=@literal'`);
  assert.equal(ed.method, 'POST');
  assert.equal(ed.body.mode, 'formdata');
  assert.deepEqual(ed.body.formdata.map((f) => [f.key, f.type, f.type === 'file' ? f.src : f.value]),
    [['name', 'text', 'Ada'], ['doc', 'file', '/tmp/a.pdf'], ['raw', 'text', '@literal']]);
});

test('-G moves data into the query string; -I is HEAD; -u and user:pass@ become Basic auth', () => {
  const g = parseCurl(`curl -G https://h.example/search -d q=1 --data-urlencode 'name=a b'`);
  assert.equal(g.method, 'GET');
  assert.equal(g.url, 'https://h.example/search?q=1&name=a%20b');
  assert.equal(g.body.mode, 'none');
  assert.equal(parseCurl('curl -I https://h.example').method, 'HEAD');
  assert.deepEqual(parseCurl('curl -u ada:s3:cr3t https://h.example').auth, { type: 'basic', username: 'ada', password: 's3:cr3t' });
  const inUrl = parseCurl('curl https://ada:p%40ss@h.example/x');
  assert.deepEqual(inUrl.auth, { type: 'basic', username: 'ada', password: 'p@ss' });
  assert.equal(inUrl.url, 'https://h.example/x'); // the password never stays in the URL
});

test('flags with values are skipped without eating the URL; --json sets JSON headers', () => {
  const ed = parseCurl(`curl -s -L -o out.json --max-time 5 --compressed https://h.example/x`);
  assert.equal(ed.url, 'https://h.example/x');
  const j = parseCurl(`curl --json '{"a":1}' https://h.example/x`);
  assert.equal(header(j, 'content-type'), 'application/json');
  assert.equal(header(j, 'accept'), 'application/json');
});

test('non-JSON, non-form data stays raw text', () => {
  const ed = parseCurl(`curl https://h.example -H 'Content-Type: text/xml' -d '<a>1</a>'`);
  assert.deepEqual([ed.body.mode, ed.body.lang, ed.body.raw], ['raw', 'text', '<a>1</a>']);
});

test('refuses what is not a usable cURL command', () => {
  assert.throws(() => parseCurl('wget https://h.example'), /should start with curl/);
  assert.throws(() => parseCurl('curl -s'), /No URL/);
  assert.throws(() => parseCurl('curl -X "GET; rm -rf ~" https://h.example'), /isn't a valid HTTP method/);
  assert.throws(() => parseCurl('curl https://h.example -H'), /-H needs a value/);
});

test('a backslash ending a line inside single quotes stays in the body (only outside quotes is it a continuation)', () => {
  const ed = parseCurl("curl https://h.example/a \\\n  -H 'Content-Type: text/plain' \\\n  --data-raw 'line one \\\nline two'");
  assert.equal(ed.body.raw, 'line one \\\nline two');
  assert.equal(header(ed, 'content-type'), 'text/plain');
  const dq = parseCurl('curl https://h.example/a -d "joined \\\nhere"');
  assert.equal(dq.body.raw, 'joined here'); // in double quotes the shell joins the lines
});
