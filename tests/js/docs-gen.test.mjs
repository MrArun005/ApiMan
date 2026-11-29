import { test } from 'node:test';
import assert from 'node:assert/strict';
import { collectionDocsHtml, markdownHtml } from '../../js/docs-gen.js';

const COL = {
  info: { name: 'Shop <API>', description: '# Welcome\nUse **staging** first.' },
  variable: [{ key: 'baseUrl', value: 'https://api.shop.example' }, { key: 'apiToken', value: 's3cret-token' }],
  item: [{ name: 'Orders', description: 'Everything about orders', item: [{
    name: 'Get order', request: {
      method: 'GET', url: '{{baseUrl}}/orders/:id?expand=items&api_key=k-123',
      header: [{ key: 'Authorization', value: 'Bearer live-abc' }, { key: 'Accept', value: 'application/json' }],
      auth: { type: 'bearer', bearer: [{ key: 'token', value: 'tok-xyz' }] }, description: 'Returns one order. See [the guide](https://docs.example/x).',
    },
    response: [{ name: 'Found', code: 200, header: [{ key: 'Set-Cookie', value: 'sid=abc' }], body: '{"id":"<1>"}' }],
  }] }, { name: 'Create', request: { method: 'POST', url: '{{baseUrl}}/orders', body: { mode: 'raw', raw: '{"qty":1,"password":"hunter2","card":{"api_key":"ak-9"}}' } } }],
};

test('collection docs: every request, folders in the nav, examples, a cURL line', () => {
  const html = collectionDocsHtml(COL, { generated: 'today' });
  assert.match(html, /<title>Shop &lt;API&gt;: API docs<\/title>/);
  assert.match(html, /2 requests/);
  assert.match(html, /href="#folder-orders"/);
  assert.match(html, /<h3>Get order<\/h3>/);
  assert.match(html, /<h2>Welcome<\/h2>|<h3>Welcome<\/h3>/);
  assert.match(html, /<a href="https:\/\/docs\.example\/x" rel="noopener noreferrer">the guide<\/a>/);
  assert.match(html, /curl -X POST &#39;\{\{baseUrl\}\}\/orders&#39;/);
  assert.match(html, /\{&quot;id&quot;:&quot;&lt;1&gt;&quot;\}/); // example bodies escaped
  assert.match(html, /https:\/\/api\.shop\.example/);       // an address variable is shown
});

test('collection docs never carry secrets', () => {
  const html = collectionDocsHtml(COL);
  for (const secret of ['live-abc', 'tok-xyz', 'k-123', 's3cret-token', 'sid=abc', 'hunter2', 'ak-9']) assert.ok(!html.includes(secret), secret);
  assert.match(html, /Bearer token/);                         // the auth type, not the token
  assert.match(html, /api_key=•••/);
});

test('markdown is escaped before it is formatted; only http(s) links', () => {
  assert.equal(markdownHtml('<script>x</script>'), '<p>&lt;script&gt;x&lt;/script&gt;</p>');
  assert.ok(!markdownHtml('[x](javascript:alert(1))').includes('href'));
  assert.equal(markdownHtml('- a\n- b'), '<ul>\n<li>a</li>\n<li>b</li>\n</ul>');
  assert.equal(markdownHtml('```\n<b>\n```'), '<pre>&lt;b&gt;</pre>');
});

test('collection docs: secrets in URLs, tables, non-JSON bodies, GraphQL and variables stay out', () => {
  const col = {
    info: { name: 'Leaky' },
    variable: [{ key: 'baseUrl', value: 'https://api.example.com' }, { key: 'dbUrl', value: 'postgres://admin:hunter2@db/x' },
      { key: 'slackWebhookUrl', value: 'https://hooks.slack.com/services/T000/B000/XXXXXXXXXXXXXXXXXXXXXXXXSECRET' }, { key: 'privateKeyPath', value: '/keys/pk.pem' }],
    item: [
      { name: 'A', request: { method: 'GET', url: 'https://user:URLPWD@host/x?key=GOOGLEKEY&sig=SIG123&auth_code=AUTHC&page=2' } },
      { name: 'B', request: { method: 'POST', url: '{{baseUrl}}/b', body: { mode: 'raw', raw: '{"n": {{n}}, "password": "RAWPWD", "access_key": 99}' } } },
      { name: 'C', request: { method: 'POST', url: '{{baseUrl}}/c', body: { mode: 'graphql', graphql: { query: '{ me }', variables: '{"password":"GQLPWD"}' } } } },
      { name: 'D', request: { method: 'POST', url: '{{baseUrl}}/d', body: { mode: 'urlencoded', urlencoded: [{ key: 'client_secret', value: 'CSEC' }, { key: 'sig', value: 'FORMSIG' }] } } },
    ],
  };
  const html = collectionDocsHtml(col);
  for (const s of ['URLPWD', 'GOOGLEKEY', 'SIG123', 'AUTHC', 'RAWPWD', 'access_key&quot;: 99', 'GQLPWD', 'CSEC', 'FORMSIG', 'hunter2', 'XXXXSECRET', '/keys/pk.pem']) assert.ok(!html.includes(s), s);
  assert.match(html, /https:\/\/api\.example\.com/); // a plain address variable is still shown
  assert.match(html, /page=2/);
});
