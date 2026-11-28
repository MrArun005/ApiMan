import { test } from 'node:test';
import assert from 'node:assert/strict';
import { isOpenApi, openApiToCollection } from '../../js/openapi.js';
import { parseSpecText } from '../../js/yaml.js';
import { fromItem, eachRequest } from '../../js/model.js';
import { SCHEMA_V21 } from '../../js/util.js';

const SPEC = `openapi: 3.0.3
info:
  title: Shop
  version: "2.1"
servers:
  - url: https://{region}.shop.example/v2/
    variables:
      region:
        default: eu
tags:
  - name: orders
    description: Orders and their items
security:
  - bearerAuth: []
paths:
  /orders/{orderId}:
    parameters:
      - name: orderId
        in: path
        required: true
        schema: { type: string, format: uuid }
    get:
      tags: [orders]
      summary: Get an order
      parameters:
        - name: expand
          in: query
          schema: { type: array, items: { type: string, enum: [items, customer] } }
          required: true
        - name: debug
          in: query
          schema: { type: boolean }
        - name: X-Trace
          in: header
          example: abc
      responses:
        "200":
          description: The order
          content:
            application/json:
              schema: { $ref: "#/components/schemas/Order" }
        "404":
          description: No such order
  /health:
    get:
      operationId: health
      security: []
      responses:
        2XX: { description: up }
  /orders:
    post:
      tags: [orders]
      summary: Create an order
      security:
        - apiKey: []
      requestBody:
        content:
          application/json:
            schema: { $ref: "#/components/schemas/Order" }
      responses:
        default: { description: anything }
components:
  securitySchemes:
    bearerAuth: { type: http, scheme: bearer }
    apiKey: { type: apiKey, in: header, name: X-Api-Key }
  schemas:
    Order:
      type: object
      required: [id, total]
      properties:
        id: { type: string, readOnly: true, format: uuid }
        total: { type: number, minimum: 1 }
        status: { type: string, enum: [new, paid] }
        createdAt: { type: string, format: date-time }
        parent: { $ref: "#/components/schemas/Order" }
        lines:
          type: array
          items: { type: object, properties: { sku: { type: string, example: A-1 } } }
`;

test('isOpenApi recognises OpenAPI 3 and Swagger 2 only', () => {
  assert.ok(isOpenApi({ openapi: '3.1.0', paths: {} }));
  assert.ok(isOpenApi({ swagger: '2.0', paths: {} }));
  assert.ok(!isOpenApi({ swagger: '1.2', paths: {} }));
  assert.ok(!isOpenApi({ info: {}, item: [] }));
  assert.ok(!isOpenApi(null));
});

test('OpenAPI 3: base URL from servers, folders by tag, auth at collection and request level', () => {
  const col = openApiToCollection(parseSpecText(SPEC));
  assert.equal(col.info.name, 'Shop 2.1');
  assert.equal(col.info.schema, SCHEMA_V21);
  assert.deepEqual(col.variable, [{ key: 'baseUrl', value: 'https://eu.shop.example/v2' }, { key: 'bearerToken', value: '' }, { key: 'apiKey', value: '' }]);
  assert.deepEqual(col.auth, { type: 'bearer', bearer: [{ key: 'token', value: '{{bearerToken}}', type: 'string' }] });
  assert.deepEqual(col.item.map((i) => i.name), ['orders', 'health']);
  assert.equal(col.item[0].description, 'Orders and their items');
  const [get, post] = col.item[0].item;
  assert.equal(col.item[1].request.auth.type, 'noauth'); // security: [] opts out
  assert.equal(get.request.auth, undefined); // same as the collection's: inherited
  assert.deepEqual(post.request.auth.apikey.map((p) => p.value), ['X-Api-Key', '{{apiKey}}', 'header']);
});

test('parameters: path variables, required vs optional query (optional ones disabled), headers', () => {
  const get = openApiToCollection(parseSpecText(SPEC)).item[0].item[0];
  assert.equal(get.request.url.raw, '{{baseUrl}}/orders/:orderId?expand=items');
  assert.deepEqual(get.request.url.variable, [{ key: 'orderId', value: '3fa85f64-5717-4562-b3fc-2c963f66afa6' }]);
  assert.deepEqual(get.request.url.query, [{ key: 'expand', value: 'items' }, { key: 'debug', value: 'true', disabled: true }]);
  assert.deepEqual(get.request.header, [{ key: 'X-Trace', value: 'abc', disabled: true }]);
  // and the editor reads it like any Postman item
  const ed = fromItem(get);
  assert.deepEqual(ed.pathVars.map((v) => v.key), ['orderId']);
  assert.deepEqual(ed.params.map((p) => [p.key, p.disabled]), [['expand', false], ['debug', true]]);
});

test('request bodies are examples from the schema: readOnly left out, $ref cycles stopped', () => {
  const post = openApiToCollection(parseSpecText(SPEC)).item[0].item[1];
  assert.deepEqual(post.request.header, [{ key: 'Content-Type', value: 'application/json' }]);
  const body = JSON.parse(post.request.body.raw);
  assert.deepEqual(body, { total: 1, status: 'new', createdAt: '2024-01-01T00:00:00Z', lines: [{ sku: 'A-1' }] }); // parent: Order inside Order stops
});

test('contract tests: documented statuses, required fields only when that 2xx comes back', () => {
  const col = openApiToCollection(parseSpecText(SPEC));
  const exec = (item) => (item.event ? item.event[0].script.exec.join('\n') : '');
  const get = exec(col.item[0].item[0]);
  assert.match(get, /pm\.test\("Status is one the spec documents \(200, 404\)"/);
  assert.match(get, /if \(pm\.response\.code === 200\) \{[\s\S]*to\.have\.property\("id"\)[\s\S]*to\.have\.property\("total"\)/);
  assert.match(exec(col.item[1]), /\(code >= 200 && code < 300\)/);
  assert.equal(col.item[0].item[1].event, undefined); // "default" documents everything: no status test
});

test('Swagger 2: host + basePath, body and form parameters', () => {
  const col = openApiToCollection({
    swagger: '2.0', info: { title: 'Old' }, host: 'old.example', basePath: '/api', schemes: ['http'],
    securityDefinitions: { basic: { type: 'basic' } }, security: [{ basic: [] }],
    paths: {
      '/pets': { post: { parameters: [{ in: 'body', name: 'b', schema: { type: 'object', properties: { name: { type: 'string', example: 'Rex' } } } }] } },
      '/upload': { post: { consumes: ['multipart/form-data'], parameters: [{ in: 'formData', name: 'file', type: 'file' }, { in: 'formData', name: 'note', type: 'string', required: true }] } },
      '/login': { post: { parameters: [{ in: 'formData', name: 'user', type: 'string' }] } },
    },
  });
  assert.equal(col.variable[0].value, 'http://old.example/api');
  assert.equal(col.auth.type, 'basic');
  const [pets, upload, login] = col.item;
  assert.equal(pets.name, 'POST /pets');
  assert.deepEqual(JSON.parse(pets.request.body.raw), { name: 'Rex' });
  assert.deepEqual(upload.request.body.formdata, [{ key: 'file', type: 'file', src: [] }, { key: 'note', value: 'string', type: 'text' }]);
  assert.deepEqual(login.request.body, { mode: 'urlencoded', urlencoded: [{ key: 'user', value: 'string', disabled: true }] });
  assert.deepEqual(login.request.header, [{ key: 'Content-Type', value: 'application/x-www-form-urlencoded' }]);
});

test('a spec without operations is refused; external $refs are not followed', () => {
  assert.throws(() => openApiToCollection({ openapi: '3.0.0', paths: {} }), /no operations/);
  const col = openApiToCollection({ openapi: '3.0.0', paths: { '/x': { get: { parameters: [{ $ref: 'https://evil.example/p.json' }], responses: {} } } } });
  let n = 0;
  eachRequest(col.item, () => n++);
  assert.equal(n, 1);
  assert.equal(col.variable[0].value, 'http://localhost');
});

test('OpenAPI responses become saved examples a mock server can answer with', () => {
  const col = openApiToCollection(parseSpecText(SPEC));
  const get = col.item.find((f) => f.name === 'orders').item.find((i) => i.name === 'Get an order');
  assert.deepEqual(get.response.map((r) => [r.name, r.code]), [['200 The order', 200]]); // 404 documents no body: left out
  const ok = get.response[0];
  assert.deepEqual(ok.header, [{ key: 'Content-Type', value: 'application/json' }]);
  const body = JSON.parse(ok.body);
  assert.ok('id' in body && 'total' in body);           // readOnly fields are in a response
  assert.equal(ok.originalRequest.method, 'GET');
  const health = col.item.find((i) => i.name === 'health');
  assert.deepEqual(health.response, []);                // 2XX is a range, not a status
  const sw = openApiToCollection({ swagger: '2.0', info: { title: 'S', version: '1' }, paths: { '/p': { get: { responses: { 201: { description: 'Made', examples: { 'application/json': { ok: true } } } } } } } });
  assert.deepEqual(JSON.parse(sw.item[0].response[0].body), { ok: true });
});
