// OpenAPI / Swagger -> Postman collection.
// Pure: no DOM, and it imports only pure modules (tests/js loads it in Node).
import { SCHEMA_V21 } from './util.js';

// ---------- OpenAPI / Swagger ----------
export const isOpenApi = (d) => !!d && typeof d === 'object' && !Array.isArray(d) && (typeof d.openapi === 'string' || String(d.swagger) === '2.0') && !!d.paths && typeof d.paths === 'object';

/** OpenAPI 3.x or Swagger 2.0 → a Postman v2.1 collection: folders by tag, example bodies, auth, and contract tests. */
export function openApiToCollection(spec) {
  const v2 = !spec.openapi;
  const METHODS = ['get', 'put', 'post', 'delete', 'options', 'head', 'patch', 'trace'];
  const isObj = (o) => !!o && typeof o === 'object' && !Array.isArray(o);
  const pointer = (ref) => {
    if (typeof ref !== 'string' || !ref.startsWith('#/')) return undefined; // external files can't be followed
    let cur = spec;
    for (const part of ref.slice(2).split('/')) {
      const k = decodeURIComponent(part).replace(/~1/g, '/').replace(/~0/g, '~');
      if (!cur || typeof cur !== 'object' || !Object.hasOwn(cur, k)) return undefined;
      cur = cur[k];
    }
    return cur;
  };
  const deref = (o) => { for (let n = 0; isObj(o) && typeof o.$ref === 'string' && n < 20; n++) o = pointer(o.$ref); return isObj(o) ? o : {}; };
  const str = (v) => (v == null ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v));

  // Example value for a schema: example > default > enum > type. A $ref already being expanded stops the cycle.
  const sample = (schema, stack = [], mode = 'request') => {
    if (stack.length > 12) return undefined;
    const ref = isObj(schema) && typeof schema.$ref === 'string' ? schema.$ref : null;
    if (ref && stack.includes(ref)) return undefined;
    const st = ref ? [...stack, ref] : [...stack, null];
    const s = deref(schema);
    if (s.example !== undefined) return s.example;
    if (Array.isArray(s.examples) && s.examples.length) return s.examples[0];
    if (s.const !== undefined) return s.const;
    if (s.default !== undefined) return s.default;
    if (Array.isArray(s.enum) && s.enum.length) return s.enum[0];
    if (Array.isArray(s.allOf)) {
      const parts = s.allOf.map((x) => sample(x, st, mode));
      const own = isObj(s.properties) ? sample({ ...s, allOf: undefined }, st, mode) : undefined;
      if ([...parts, own].every((p) => p === undefined || isObj(p))) return Object.assign({}, ...parts.filter(Boolean), own || {});
      return parts.find((p) => p !== undefined);
    }
    for (const k of ['oneOf', 'anyOf']) if (Array.isArray(s[k]) && s[k].length) return sample(s[k][0], st, mode);
    const type = Array.isArray(s.type) ? s.type.find((x) => x !== 'null') : s.type;
    if (type === 'object' || (!type && (isObj(s.properties) || isObj(s.additionalProperties)))) {
      const o = {};
      for (const [k, p] of Object.entries(isObj(s.properties) ? s.properties : {})) {
        const pd = deref(p);
        if ((mode === 'request' && pd.readOnly) || (mode === 'response' && pd.writeOnly)) continue;
        const v = sample(p, st, mode);
        if (v !== undefined) o[k] = v;
      }
      if (!Object.keys(o).length && isObj(s.additionalProperties)) { const v = sample(s.additionalProperties, st, mode); if (v !== undefined) o.key = v; }
      return o;
    }
    if (type === 'array') { const v = sample(s.items, st, mode); return v === undefined ? [] : [v]; }
    if (type === 'integer' || type === 'number') return typeof s.minimum === 'number' ? s.minimum : 0;
    if (type === 'boolean') return true;
    if (type === 'string' || (!type && s.format)) {
      return ({ 'date-time': '2024-01-01T00:00:00Z', date: '2024-01-01', time: '12:00:00', email: 'user@example.com', uuid: '3fa85f64-5717-4562-b3fc-2c963f66afa6',
        uri: 'https://example.com', url: 'https://example.com', hostname: 'example.com', ipv4: '192.0.2.1', ipv6: '2001:db8::1', byte: 'U3dhZ2dlciByb2Nrcw==',
        password: 'password', binary: '' })[s.format] ?? 'string';
    }
    return undefined;
  };
  const paramValue = (p) => {
    if (p.example !== undefined) return str(p.example);
    if (isObj(p.examples)) { const e = deref(Object.values(p.examples)[0]); if (e.value !== undefined) return str(e.value); }
    const v = sample(v2 ? p : (p.schema || {}));
    return Array.isArray(v) ? v.map(str).join(',') : str(v);
  };

  // Base URL → the {{baseUrl}} collection variable
  let baseUrl;
  if (v2) {
    const scheme = (Array.isArray(spec.schemes) && spec.schemes[0]) || 'https';
    baseUrl = spec.host ? `${scheme}://${spec.host}${spec.basePath || ''}` : String(spec.basePath || '');
  } else {
    const srv = Array.isArray(spec.servers) && isObj(spec.servers[0]) ? spec.servers[0] : { url: '' };
    baseUrl = String(srv.url || '').replace(/{([^{}]+)}/g, (m, k) => { const d = isObj(srv.variables) && isObj(srv.variables[k]) ? srv.variables[k].default : undefined; return d != null ? String(d) : m; });
  }
  baseUrl = baseUrl.replace(/\/+$/, '');
  if (!/^[a-z][\w+.-]*:\/\//i.test(baseUrl)) baseUrl = 'http://localhost' + (baseUrl && !baseUrl.startsWith('/') ? '/' : '') + baseUrl;
  const variable = [{ key: 'baseUrl', value: baseUrl }];
  const addVar = (key) => { if (!variable.some((v) => v.key === key)) variable.push({ key, value: '' }); };

  // Auth → collection auth plus per-request overrides
  const schemes = (v2 ? spec.securityDefinitions : spec.components && spec.components.securitySchemes) || {};
  const pair = (o) => Object.entries(o).map(([key, value]) => ({ key, value, type: 'string' }));
  const authFor = (security) => {
    if (!Array.isArray(security)) return undefined;
    if (!security.length || security.some((r) => isObj(r) && !Object.keys(r).length)) return { type: 'noauth' };
    for (const req of security) {
      for (const name of Object.keys(isObj(req) ? req : {})) {
        const sc = deref(isObj(schemes) ? schemes[name] : undefined);
        const type = String(sc.type || '').toLowerCase();
        if ((type === 'http' && /^bearer$/i.test(sc.scheme)) || type === 'oauth2' || type === 'openidconnect') {
          addVar('bearerToken');
          return { type: 'bearer', bearer: pair({ token: '{{bearerToken}}' }) };
        }
        if ((type === 'http' && /^basic$/i.test(sc.scheme)) || type === 'basic') {
          addVar('username'); addVar('password');
          return { type: 'basic', basic: pair({ username: '{{username}}', password: '{{password}}' }) };
        }
        if (type === 'apikey' && (sc.in === 'header' || sc.in === 'query') && sc.name) {
          addVar('apiKey');
          return { type: 'apikey', apikey: pair({ key: String(sc.name), value: '{{apiKey}}', in: sc.in }) };
        }
      }
    }
    return undefined;
  };
  const colAuth = authFor(spec.security);

  // Contract tests from the documented responses: the status is one the spec lists, and a 2xx body has its required fields
  // (registered only when that status comes back, so a 404 never reports a passing body check).
  /** The spec's documented responses as saved examples (what a mock server answers): its example, else one built from the schema. */
  const examplesFor = (responses, request) => Object.entries(responses).filter(([c]) => /^\d{3}$/.test(c)).slice(0, 8).flatMap(([c, raw]) => {
    const r = deref(raw);
    let value, ct = 'application/json';
    if (v2) {
      if (isObj(r.examples)) { const k = Object.keys(r.examples).find((x) => /json/i.test(x)) || Object.keys(r.examples)[0]; if (k) { value = r.examples[k]; ct = k; } }
      if (value === undefined && r.schema) value = sample(r.schema, [], 'response');
    } else if (isObj(r.content)) {
      const k = Object.keys(r.content).find((x) => /json/i.test(x)) || Object.keys(r.content)[0];
      const media = deref(r.content[k]);
      ct = k;
      if (media.example !== undefined) value = media.example;
      else if (isObj(media.examples) && Object.keys(media.examples).length) value = deref(Object.values(media.examples)[0]).value;
      else if (media.schema) value = sample(media.schema, [], 'response');
    }
    if (value === undefined && !/^2/.test(c)) return [];
    const jsonText = (t) => { try { JSON.parse(t); return true; } catch { return false; } }; // a JSON example written as a string
    const body = value === undefined ? '' : typeof value === 'string' && (!/json/i.test(ct) || jsonText(value)) ? value : JSON.stringify(value, null, 2);
    const label = String(r.description || '').split('\n')[0].trim().slice(0, 80);
    return [{ name: label ? `${c} ${label}` : c, code: Number(c), header: body ? [{ key: 'Content-Type', value: ct }] : [], body, originalRequest: request }];
  });
  const testFor = (responses) => {
    const codes = Object.keys(responses);
    const exact = codes.filter((c) => /^\d{3}$/.test(c)).map(Number);
    const ranges = codes.filter((c) => /^[1-5]XX$/i.test(c)).map((c) => Number(c[0]));
    const lines = [];
    if ((exact.length || ranges.length) && !codes.includes('default')) {
      const cond = [exact.length ? `${JSON.stringify(exact)}.includes(code)` : '', ...ranges.map((r) => `(code >= ${r}00 && code < ${r + 1}00)`)].filter(Boolean).join(' || ');
      const label = [...exact, ...ranges.map((r) => `${r}xx`)].join(', ');
      lines.push(`pm.test("Status is one the spec documents (${label})", () => {`, '  const code = pm.response.code;', `  pm.expect(${cond}, "got " + code).to.be.true;`, '});');
    }
    const ok = exact.find((c) => c >= 200 && c < 300);
    if (ok) {
      const r = deref(responses[String(ok)]);
      let schema = v2 ? r.schema : undefined;
      if (!v2 && isObj(r.content)) { const ct = Object.keys(r.content).find((k) => /json/i.test(k)); if (ct) schema = deref(r.content[ct]).schema; }
      const s = deref(schema);
      const required = Array.isArray(s.required) ? s.required.filter((k) => typeof k === 'string' && !(isObj(s.properties) && deref(s.properties[k]).writeOnly)) : [];
      if (required.length) {
        lines.push(...(lines.length ? [''] : []), `if (pm.response.code === ${ok}) {`, `  pm.test("${ok} body has the required fields", () => {`, '    const body = pm.response.json();',
          ...required.map((k) => `    pm.expect(body).to.have.property(${JSON.stringify(k)});`), '  });', '}');
      } else if (s.type === 'array') {
        lines.push(...(lines.length ? [''] : []), `if (pm.response.code === ${ok}) {`, `  pm.test("${ok} body is a list", () => {`, '    pm.expect(Array.isArray(pm.response.json())).to.be.true;', '  });', '}');
      }
    }
    return lines.length ? [{ listen: 'test', script: { type: 'text/javascript', exec: lines } }] : undefined;
  };

  // Body: JSON / form / multipart / XML / text / binary, with an example filled in
  const pickType = (content) => {
    const keys = Object.keys(content);
    return keys.find((k) => /^application\/([\w.-]+\+)?json/i.test(k)) || keys.find((k) => /x-www-form-urlencoded/i.test(k)) || keys.find((k) => /multipart\/form-data/i.test(k))
      || keys.find((k) => /xml/i.test(k)) || keys.find((k) => /^text\//i.test(k)) || keys.find((k) => /json/i.test(k)) || keys[0];
  };
  const formFields = (schema, multipart) => {
    const s = deref(schema);
    const props = Object.assign({}, ...(Array.isArray(s.allOf) ? s.allOf.map((x) => deref(x).properties || {}) : []), isObj(s.properties) ? s.properties : {});
    const required = Array.isArray(s.required) ? s.required : [];
    return Object.entries(props).filter(([, p]) => !deref(p).readOnly).map(([key, p]) => {
      const pd = deref(p);
      const desc = pd.description ? { description: String(pd.description) } : {};
      if (multipart && (pd.format === 'binary' || pd.format === 'base64' || (pd.type === 'array' && deref(pd.items).format === 'binary'))) return { key, type: 'file', src: [], ...desc };
      const v = sample(p);
      return { key, value: Array.isArray(v) ? v.map(str).join(',') : str(v), type: 'text', ...(required.includes(key) || !required.length ? {} : { disabled: true }), ...desc };
    });
  };
  const rawBody = (raw, language) => ({ mode: 'raw', raw, options: { raw: { language } } });
  const bodyFor = (op, params) => {
    if (v2) {
      const b = params.find((p) => p.in === 'body');
      if (b) { const ex = sample(b.schema || {}); return { contentType: 'application/json', body: rawBody(ex === undefined ? '' : JSON.stringify(ex, null, 2), 'json') }; }
      const form = params.filter((p) => p.in === 'formData');
      if (!form.length) return null;
      const consumes = Array.isArray(op.consumes) ? op.consumes : Array.isArray(spec.consumes) ? spec.consumes : [];
      const multipart = form.some((p) => p.type === 'file') || consumes.some((c) => /multipart/i.test(c));
      const fields = form.map((p) => (p.type === 'file' ? { key: String(p.name), type: 'file', src: [] }
        : { key: String(p.name), value: paramValue(p), type: 'text', ...(p.required ? {} : { disabled: true }), ...(p.description ? { description: String(p.description) } : {}) }));
      return multipart ? { body: { mode: 'formdata', formdata: fields } }
        : { contentType: 'application/x-www-form-urlencoded', body: { mode: 'urlencoded', urlencoded: fields.map(({ type, ...f }) => f) } };
    }
    const rb = deref(op.requestBody);
    if (!isObj(rb.content) || !Object.keys(rb.content).length) return null;
    const ct = pickType(rb.content);
    const media = deref(rb.content[ct]);
    let ex = media.example;
    if (ex === undefined && isObj(media.examples)) ex = deref(Object.values(media.examples)[0]).value;
    if (ex === undefined) ex = sample(media.schema || {});
    if (/x-www-form-urlencoded/i.test(ct)) return { contentType: ct, body: { mode: 'urlencoded', urlencoded: formFields(media.schema).map(({ type, ...f }) => f) } };
    if (/multipart\/form-data/i.test(ct)) return { body: { mode: 'formdata', formdata: formFields(media.schema, true) } }; // the client sets the boundary
    if (/json/i.test(ct)) return { contentType: ct, body: rawBody(ex === undefined ? '' : JSON.stringify(ex, null, 2), 'json') };
    if (/xml/i.test(ct)) return { contentType: ct, body: rawBody(typeof ex === 'string' ? ex : '', 'xml') };
    if (/octet-stream|^image\/|^audio\/|^video\/|\/pdf$|\/zip$/i.test(ct)) return { contentType: ct, body: { mode: 'file', file: {} } };
    return { contentType: ct, body: rawBody(typeof ex === 'string' ? ex : ex === undefined ? '' : JSON.stringify(ex, null, 2), 'text') };
  };

  // Requests, in folders by first tag (spec's tag order first), untagged ones at the top level
  const folders = new Map();
  for (const t of Array.isArray(spec.tags) ? spec.tags : []) if (isObj(t) && t.name != null && !folders.has(String(t.name))) folders.set(String(t.name), { desc: t.description, items: [] });
  const loose = [];
  let count = 0;
  const handled = /^(accept|content-type|authorization)$/i;
  const kv = (p) => ({ key: String(p.name), value: paramValue(p), ...(p.required ? {} : { disabled: true }), ...(p.description ? { description: String(p.description) } : {}) });
  const varName = (n) => String(n).replace(/[^\w-]/g, '_');
  for (const [path, rawItem] of Object.entries(spec.paths)) {
    const pathItem = deref(rawItem);
    const shared = Array.isArray(pathItem.parameters) ? pathItem.parameters : [];
    for (const m of METHODS) {
      if (!isObj(pathItem[m])) continue;
      const op = pathItem[m];
      const byKey = new Map(); // operation parameters override path-level ones with the same name and location
      for (const p of [...shared, ...(Array.isArray(op.parameters) ? op.parameters : [])]) { const d = deref(p); if (d.name != null && d.in) byKey.set(`${d.in}:${d.name}`, d); }
      const params = [...byKey.values()];
      const urlPath = ('/' + String(path).replace(/^\/+/, '')).replace(/{([^{}/]+)}/g, (mm, k) => `:${varName(k)}`);
      const query = params.filter((p) => p.in === 'query').map(kv);
      const header = params.filter((p) => p.in === 'header' && !handled.test(p.name)).map(kv);
      const qs = query.filter((q) => !q.disabled).map((q) => `${q.key}=${q.value}`).join('&');
      const pathVars = params.filter((p) => p.in === 'path').map((p) => ({ key: varName(p.name), value: paramValue(p), ...(p.description ? { description: String(p.description) } : {}) }));
      const url = { raw: `{{baseUrl}}${urlPath}${qs ? '?' + qs : ''}`, host: ['{{baseUrl}}'], path: urlPath.split('/').filter(Boolean), ...(query.length ? { query } : {}), ...(pathVars.length ? { variable: pathVars } : {}) };
      const b = bodyFor(op, params);
      if (b && b.contentType) header.unshift({ key: 'Content-Type', value: b.contentType });
      const responses = isObj(op.responses) ? op.responses : {};
      const codeList = Object.entries(responses).map(([c, r]) => `- **${c}** ${String(deref(r).description || '').split('\n')[0]}`.trimEnd());
      const desc = [op.deprecated ? '**Deprecated.**' : '', op.description && String(op.description).trim() !== String(op.summary || '').trim() ? String(op.description).trim() : '', codeList.length ? `Responses:\n${codeList.join('\n')}` : ''].filter(Boolean).join('\n\n');
      const request = { method: m.toUpperCase(), header, url };
      if (b) request.body = b.body;
      if (desc) request.description = desc;
      const opAuth = authFor(op.security);
      if (opAuth && JSON.stringify(opAuth) !== JSON.stringify(colAuth)) request.auth = opAuth;
      const item = { name: String(op.summary || op.operationId || `${m.toUpperCase()} ${path}`).replace(/\s+/g, ' ').trim().slice(0, 200), request, response: examplesFor(responses, request) };
      const ev = testFor(responses);
      if (ev) item.event = ev;
      const tag = Array.isArray(op.tags) && op.tags.length ? String(op.tags[0]) : null;
      if (tag) { if (!folders.has(tag)) folders.set(tag, { items: [] }); folders.get(tag).items.push(item); } else loose.push(item);
      count++;
    }
  }
  if (!count) throw new Error('This OpenAPI spec has no operations under "paths".');
  const info = isObj(spec.info) ? spec.info : {};
  const col = {
    info: { name: String(info.title || 'Imported API') + (info.version ? ` ${info.version}` : ''), schema: SCHEMA_V21, ...(info.description ? { description: String(info.description) } : {}) },
    item: [...[...folders].filter(([, f]) => f.items.length).map(([name, f]) => ({ name, ...(f.desc ? { description: String(f.desc) } : {}), item: f.items })), ...loose],
    variable,
  };
  if (colAuth && colAuth.type !== 'noauth') col.auth = colAuth;
  return col;
}
