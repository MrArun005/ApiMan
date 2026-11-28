import { test } from 'node:test';
import assert from 'node:assert/strict';
import { parseSpecText } from '../../js/yaml.js';

test('block mappings, sequences, comments and scalar types', () => {
  const doc = parseSpecText(`openapi: 3.0.0   # a comment
info:
  title: "Pets: API"
  version: '1.0'
paths:
  /pets/{id}:
    get:
      tags: [pets, 'read only']
      parameters:
        - name: id
          in: path
          required: true
        - name: verbose
          required: false
nums: [1, 2.5, -3, null, ~]
str: 'it''s'
esc: "a\\tb\\u00e9 # not a comment"
empty:
`);
  assert.deepEqual(doc.info, { title: 'Pets: API', version: '1.0' });
  assert.equal(doc.openapi, '3.0.0');
  assert.deepEqual(doc.paths['/pets/{id}'].get.tags, ['pets', 'read only']);
  assert.deepEqual(doc.paths['/pets/{id}'].get.parameters, [{ name: 'id', in: 'path', required: true }, { name: 'verbose', required: false }]);
  assert.deepEqual(doc.nums, [1, 2.5, -3, null, null]);
  assert.equal(doc.str, "it's");
  assert.equal(doc.esc, 'a\tbé # not a comment');
  assert.equal(doc.empty, null);
});

test('literal and folded blocks', () => {
  const doc = parseSpecText('a: |\n  line one\n  line two\nb: >\n  folded\n  text\nc: 1\n');
  assert.equal(doc.a, 'line one\nline two\n');
  assert.equal(doc.b, 'folded text\n');
  assert.equal(doc.c, 1);
});

test('<< merges a mapping in (own keys after it win); aliases are refused, not guessed', () => {
  assert.deepEqual(parseSpecText('use:\n  <<: {limit: 10, flag: true}\n  limit: 20\n'), { use: { limit: 20, flag: true } });
  assert.deepEqual(parseSpecText('base: &b\n  limit: 10\n'), { base: { limit: 10 } }); // the anchor itself is ignored
  assert.throws(() => parseSpecText('base: &b\n  limit: 10\ncopy: *b\n'), /aliases \(\*name\) aren't supported/);
});

test('"__proto__" is an ordinary key, never the prototype', () => {
  const doc = parseSpecText('__proto__:\n  polluted: true\n');
  assert.deepEqual(Object.keys(doc), ['__proto__']);
  assert.equal(Object.getPrototypeOf(doc), Object.prototype);
  assert.equal({}.polluted, undefined);
});

test('JSON passes straight through; flow-style YAML that is not JSON still parses', () => {
  assert.deepEqual(parseSpecText('﻿{"a": [1, {"b": null}]}'), { a: [1, { b: null }] });
  assert.deepEqual(parseSpecText('{a: 1, b: [x, y]}'), { a: 1, b: ['x', 'y'] });
});

test('broken input is reported with its line, never half-parsed', () => {
  assert.throws(() => parseSpecText('a: 1\nb: "unclosed\n'), /^Error: YAML line \d+: unclosed quote or bracket$/);
  assert.throws(() => parseSpecText('a: [1, 2\n'), /YAML line \d+: unclosed quote or bracket/);
  assert.throws(() => parseSpecText('a:\n  b: 1\n c: 2\n'), /^Error: YAML line 3: unexpected indentation$/);
});
