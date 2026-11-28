import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  envObj, colObj, merged, resolve, resolvePreview, unresolved, varCycle, missingVarMessage, dynamicVar, holdDynamicValues,
} from '../../js/vars.js';

test("scopes: disabled values are left out, and Postman's precedence applies (local > data > env > collection > globals)", () => {
  assert.deepEqual(envObj({ values: [{ key: 'a', value: 1 }, { key: 'b', value: 'x', enabled: false }, { key: '', value: 'y' }, null] }), { a: '1' });
  assert.deepEqual(colObj({ variable: [{ key: 'a', value: null }, { key: 'b', value: 'x', disabled: true }] }), { a: '' });
  const v = merged({ globals: { k: 'g', g: 'g' }, collection: { k: 'c', c: 'c' }, environment: { k: 'e' }, data: { k: 'd', d: 'd' }, local: { l: 'l' } });
  assert.deepEqual(v, { k: 'd', g: 'g', c: 'c', d: 'd', l: 'l' });
  assert.equal(merged({ globals: {}, collection: {}, environment: { k: 'e' }, local: { k: 'l' } }).k, 'l');
});

test('resolve: nested variables, spaces inside braces, unknown names left as written', () => {
  const vars = { host: 'api.example.com', base: 'https://{{host}}/v1', id: '7', path: '{{ base }}/users/{{id}}' };
  assert.equal(resolve('{{path}}?q={{missing}}', vars), 'https://api.example.com/v1/users/7?q={{missing}}');
  assert.equal(resolve(null, vars), '');
  assert.equal(resolve('{{constructor}}', vars), '{{constructor}}'); // own keys only, never Object.prototype
});

test('resolve stops on cycles instead of looping, and varCycle names the loop', () => {
  const vars = { a: '{{b}}', b: 'x{{a}}', self: '{{self}}', ok: '1' };
  assert.equal(typeof resolve('{{a}}', vars), 'string');
  assert.deepEqual(varCycle('a', vars), ['a', 'b', 'a']);
  assert.deepEqual(varCycle('self', vars), ['self', 'self']);
  assert.equal(varCycle('ok', vars), null);
  assert.equal(varCycle('missing', vars), null);
});

test('missingVarMessage explains loops, too-deep nesting and unknown names', () => {
  assert.equal(missingVarMessage(['a'], { a: '{{b}}', b: '{{a}}' }), 'Variable {{a}} refers to itself (a → b → a). Change one of them to a value.');
  const deep = {};
  for (let i = 0; i < 12; i++) deep[`v${i}`] = `{{v${i + 1}}}`;
  deep.v12 = 'end';
  assert.match(missingVarMessage(['v10'], deep), /nests other variables more than 10 levels deep/);
  assert.equal(missingVarMessage(['x'], {}), 'Unknown variable {{x}}. Define it in the environment, the collection, or Globals.');
  assert.equal(missingVarMessage(['x', 'y'], {}), 'Unknown variables {{x}}, {{y}}. Define them in the environment, the collection, or Globals.');
});

test('unresolved lists each leftover {{name}} once', () => {
  assert.deepEqual(unresolved(['{{a}} {{b}}', '{{a}}', null, 'plain']), ['a', 'b']);
});

test('dynamic variables: fresh each time, unless held (Generate code), and previews never invent values', () => {
  const g1 = resolve('{{$guid}}', {}), g2 = resolve('{{$guid}}', {});
  assert.match(g1, /^[0-9a-f-]{36}$/);
  assert.notEqual(g1, g2);
  assert.match(resolve('{{$timestamp}}', {}), /^\d{10}$/);
  assert.equal(resolve('{{$notAThing}}', {}), '{{$notAThing}}');
  assert.equal(resolve('{{$guid}}', { $guid: 'mine' }), 'mine'); // a defined variable wins over the dynamic one
  holdDynamicValues(true);
  try {
    const held = dynamicVar('$guid');
    assert.equal(dynamicVar('$guid'), held);
    assert.equal(resolve('{{$guid}}', {}), held);
  } finally { holdDynamicValues(false); }
  assert.notEqual(dynamicVar('$guid'), dynamicVar('$guid'));
  assert.equal(resolvePreview('id={{$guid}} {{name}} {{nope}}', { name: '{{first}}', first: 'Ada' }), 'id=‹$guid› Ada {{nope}}');
});
