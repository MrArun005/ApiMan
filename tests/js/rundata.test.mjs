import { test } from 'node:test';
import assert from 'node:assert/strict';
import { parseIterationData, normalizeDataRows, dataRowVars, dataSummary, DATA_ROWS_MAX } from '../../js/rundata.js';

test('CSV: RFC 4180 quoting (commas, "" and line breaks inside quotes), CRLF, BOM, blank lines', () => {
  const d = parseIterationData('﻿id,name,note\r\n1,"Smith, Ada","said ""hi""\nthen left"\r\n\r\n2,Bob,\n', 'data.csv');
  assert.equal(d.format, 'CSV');
  assert.deepEqual(d.columns, ['id', 'name', 'note']);
  assert.deepEqual(d.rows, [{ id: '1', name: 'Smith, Ada', note: 'said "hi"\nthen left' }, { id: '2', name: 'Bob', note: '' }]);
});

test('CSV errors name the line', () => {
  const bad = (text, re) => assert.throws(() => parseIterationData(text, 'x.csv'), re);
  bad('a,b\n1,2,3\n', /^Error: Line 2 has 3 values, but the header has 2 columns\.$/);
  bad('a,b\n1,x"y\n', /Line 2: a quote inside a value that isn't quoted/);
  bad('a,b\n1,"x"y\n', /Line 2: text after a closing quote/);
  bad('a,b\n1,"open\n2,3\n', /Line 2: a quoted value is never closed/);
  bad('a,,c\n1,2,3\n', /empty column name \(column 2\)/);
  bad('a,a\n1,2\n', /the column "a" twice/);
  bad('a,b\n', /header row but no data rows/);
  bad('', /The file is empty/);
});

test('JSON: an array of flat objects; columns in first-seen order; nested values refused', () => {
  const d = parseIterationData('[{"id":1,"ok":true},{"id":2,"name":null}]', 'rows.json');
  assert.equal(d.format, 'JSON');
  assert.deepEqual(d.columns, ['id', 'ok', 'name']);
  assert.deepEqual(d.rows, [{ id: 1, ok: true }, { id: 2, name: null }]);
  assert.throws(() => parseIterationData('{"id":1}', 'x.json'), /must hold an array of objects/);
  assert.throws(() => parseIterationData('[1]', 'x.json'), /Item 1 isn't an object/);
  assert.throws(() => parseIterationData('[{"a":{"b":1}}]', 'x.json'), /Item 1, "a": nested objects/);
  assert.throws(() => parseIterationData('[]', 'x.json'), /The list is empty/);
  assert.throws(() => parseIterationData('[{,]', 'x.json'), /^Error: Not valid JSON/);
});

test('format by extension, else by content', () => {
  assert.equal(parseIterationData('[{"a":1}]').format, 'JSON');
  assert.equal(parseIterationData('a\n1').format, 'CSV');
  assert.equal(parseIterationData('[x]\n1', 'weird.csv').format, 'CSV');
});

test('row limit', () => {
  const rows = JSON.stringify(Array.from({ length: DATA_ROWS_MAX + 1 }, (_, i) => ({ i })));
  assert.throws(() => parseIterationData(rows, 'big.json'), new RegExp(`more than a run can take \\(${DATA_ROWS_MAX}\\)`));
});

test('rows become string variables; the summary is short', () => {
  assert.deepEqual(dataRowVars({ n: 1, b: false, z: null, o: { x: 1 } }), { n: '1', b: 'false', z: '', o: '{"x":1}' });
  assert.deepEqual(dataRowVars(null), {});
  assert.equal(dataSummary(normalizeDataRows([{ a: 1 }])), '1 row · columns: a');
  const wide = normalizeDataRows([Object.fromEntries('abcdefghij'.split('').map((c) => [c, 1]))]);
  assert.equal(dataSummary(wide), '1 row · columns: a, b, c, d, e, f, g, h and 2 more');
});
