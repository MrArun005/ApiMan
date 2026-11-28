// Postman v2.x collection model <-> editor model, and collection tree helpers.
// Pure: no DOM, and it imports only pure modules (tests/js loads it in Node).
import { uid } from './util.js';

// =====================================================================================================
// Postman v2.x model <-> editor model
// =====================================================================================================
function kvIn(list) {
  return (Array.isArray(list) ? list : []).filter((x) => x && typeof x === 'object').map((x) => ({
    key: String(x.key ?? ''), value: x.value == null ? '' : String(x.value), disabled: !!x.disabled,
    ...(x.description ? { description: typeof x.description === 'string' ? x.description : x.description.content || '' } : {}),
  }));
}
function kvOut(rows) {
  return rows.filter((r) => r.key || r.value).map((r) => ({
    key: r.key, value: r.value, ...(r.disabled ? { disabled: true } : {}), ...(r.description ? { description: r.description } : {}),
  }));
}

export function authIn(a) {
  if (!a || typeof a !== 'object') return { type: 'inherit' };
  const get = (k) => {
    const list = a[a.type];
    if (Array.isArray(list)) { const x = list.find((e) => e && e.key === k); return x && x.value != null ? String(x.value) : ''; }
    return list && list[k] != null ? String(list[k]) : '';
  };
  switch (a.type) {
    case 'noauth': return { type: 'noauth' };
    case 'bearer': return { type: 'bearer', token: get('token') };
    case 'basic': return { type: 'basic', username: get('username'), password: get('password') };
    case 'apikey': return { type: 'apikey', key: get('key'), value: get('value'), in: get('in') === 'query' ? 'query' : 'header' };
    case 'oauth2': {
      const g = get('grant_type');
      return { type: 'oauth2', grant: g === 'client_credentials' ? 'client_credentials' : g === 'password_credentials' ? 'password' : 'authorization_code', pkce: g !== 'authorization_code',
        authUrl: get('authUrl'), tokenUrl: get('accessTokenUrl'), clientId: get('clientId'), clientSecret: get('clientSecret'), scope: get('scope'), audience: get('audience'),
        username: get('username'), password: get('password'), clientAuth: get('client_authentication') === 'body' ? 'body' : 'header', headerPrefix: get('headerPrefix') || 'Bearer', raw: a };
    }
    default: return { type: 'unsupported', raw: a };
  }
}
export function authOut(m) {
  const pairs = (o) => Object.entries(o).map(([key, value]) => ({ key, value, type: 'string' }));
  switch (m.type) {
    case 'inherit': return undefined;
    case 'noauth': return { type: 'noauth' };
    case 'bearer': return { type: 'bearer', bearer: pairs({ token: m.token }) };
    case 'basic': return { type: 'basic', basic: pairs({ username: m.username, password: m.password }) };
    case 'apikey': return { type: 'apikey', apikey: pairs({ key: m.key, value: m.value, in: m.in }) };
    case 'oauth2': { // Postman's layout; keys ApiMan doesn't edit (redirect_uri, tokenName…) are kept
      const grant_type = m.grant === 'client_credentials' ? 'client_credentials' : m.grant === 'password' ? 'password_credentials' : m.pkce === false ? 'authorization_code' : 'authorization_code_with_pkce';
      const mine = { grant_type, authUrl: m.authUrl || '', accessTokenUrl: m.tokenUrl || '', clientId: m.clientId || '', clientSecret: m.clientSecret || '', scope: m.scope || '',
        ...(m.audience ? { audience: m.audience } : {}), ...(m.grant === 'password' ? { username: m.username || '', password: m.password || '' } : {}),
        client_authentication: m.clientAuth === 'body' ? 'body' : 'header', headerPrefix: m.headerPrefix ?? 'Bearer', addTokenTo: 'header' };
      const keep = (m.raw && Array.isArray(m.raw.oauth2) ? m.raw.oauth2 : []).filter((e) => e && !Object.hasOwn(mine, e.key) && !['audience', 'username', 'password'].includes(e.key));
      return { type: 'oauth2', oauth2: [...pairs(mine), ...keep] };
    }
    default: return m.raw;
  }
}

export function blankBody() {
  return { mode: 'none', lang: 'json', raw: '', urlencoded: [], formdata: [], fileSrc: '', fileObj: null, gqlQuery: '', gqlVars: '' };
}
function bodyIn(b) {
  const body = blankBody();
  if (!b || typeof b !== 'object' || !b.mode) return body;
  if (b.mode === 'raw') {
    body.mode = 'raw';
    body.raw = String(b.raw ?? '');
    const lang = b.options && b.options.raw && b.options.raw.language;
    body.lang = ['json', 'text', 'xml', 'html', 'javascript'].includes(lang) ? lang : (/^\s*[[{]/.test(body.raw) ? 'json' : 'text');
  } else if (b.mode === 'urlencoded') {
    body.mode = 'urlencoded';
    body.urlencoded = kvIn(b.urlencoded);
  } else if (b.mode === 'formdata') {
    body.mode = 'formdata';
    body.formdata = (Array.isArray(b.formdata) ? b.formdata : []).filter((x) => x && typeof x === 'object').map((x) => ({
      key: String(x.key ?? ''), value: x.type === 'file' ? '' : String(x.value ?? ''), type: x.type === 'file' ? 'file' : 'text',
      src: Array.isArray(x.src) ? x.src.join(', ') : (x.src || ''), srcRaw: x.src, disabled: !!x.disabled, file: null,
    }));
  } else if (b.mode === 'file') {
    body.mode = 'file';
    body.fileSrc = (b.file && b.file.src) || '';
  } else if (b.mode === 'graphql') {
    body.mode = 'graphql';
    body.gqlQuery = (b.graphql && b.graphql.query) || '';
    body.gqlVars = (b.graphql && b.graphql.variables) || '';
  } else {
    body.mode = 'unsupported';
    body.unsupported = b;
  }
  return body;
}
function bodyOut(b) {
  switch (b.mode) {
    case 'raw': return { mode: 'raw', raw: b.raw, options: { raw: { language: b.lang } } };
    case 'urlencoded': return { mode: 'urlencoded', urlencoded: kvOut(b.urlencoded) };
    case 'formdata': return {
      mode: 'formdata',
      formdata: b.formdata.filter((r) => r.key || r.value || r.src || r.file).map((r) => (r.type === 'file'
        ? { key: r.key, type: 'file', src: r.file ? r.file.name : (r.srcRaw !== undefined && r.src === (Array.isArray(r.srcRaw) ? r.srcRaw.join(', ') : r.srcRaw) ? r.srcRaw : r.src), ...(r.disabled ? { disabled: true } : {}) }
        : { key: r.key, value: r.value, type: 'text', ...(r.disabled ? { disabled: true } : {}) })),
    };
    case 'file': return { mode: 'file', file: { src: b.fileObj ? b.fileObj.name : b.fileSrc } };
    case 'graphql': return { mode: 'graphql', graphql: { query: b.gqlQuery, variables: b.gqlVars } };
    case 'unsupported': return b.unsupported;
    default: return undefined;
  }
}

export function scriptIn(events, listen) {
  const ev = (Array.isArray(events) ? events : []).find((e) => e && e.listen === listen);
  if (!ev || !ev.script) return '';
  const exec = ev.script.exec;
  return Array.isArray(exec) ? exec.join('\n') : String(exec || '');
}
export function scriptsOut(events, pre, test) {
  const keep = (Array.isArray(events) ? events : []).filter((e) => e && e.listen !== 'prerequest' && e.listen !== 'test');
  const mk = (listen, code) => ({ listen, script: { type: 'text/javascript', exec: code.split('\n') } });
  if (pre.trim()) keep.push(mk('prerequest', pre));
  if (test.trim()) keep.push(mk('test', test));
  return keep.length ? keep : undefined;
}
export function docIn(d) { return typeof d === 'string' ? d : (d && d.content) || ''; }

export function urlIn(u) {
  if (!u) return { raw: '', disabled: [], pathVars: [] };
  if (typeof u === 'string') return { raw: u, disabled: [], pathVars: [] };
  const disabled = kvIn(u.query).filter((q) => q.disabled);
  const pathVars = (Array.isArray(u.variable) ? u.variable : []).filter((v) => v && typeof v === 'object')
    .map((v) => ({ ...v, key: String(v.key ?? ''), value: v.value == null ? '' : String(v.value) })); // keep type/disabled/description
  if (u.raw) return { raw: String(u.raw), disabled, pathVars };
  const host = Array.isArray(u.host) ? u.host.join('.') : (u.host || '');
  const path = Array.isArray(u.path) ? u.path.join('/') : (u.path || '');
  const q = kvIn(u.query).filter((x) => !x.disabled).map((x) => `${x.key}=${x.value}`).join('&');
  return { pathVars, raw: `${u.protocol ? u.protocol + '://' : ''}${host}${u.port ? ':' + u.port : ''}${path ? '/' + path : ''}${q ? '?' + q : ''}`, disabled };
}
/** Same split Postman uses, so files stay readable by Postman. */
function urlOut(raw, params, pathVars = []) {
  const out = { raw };
  let rest = raw.split('#')[0].split('?')[0];
  const proto = rest.match(/^([a-z][\w+.-]*):\/\//i);
  if (proto) { out.protocol = proto[1]; rest = rest.slice(proto[0].length); }
  const slash = rest.indexOf('/');
  let hostPort = slash === -1 ? rest : rest.slice(0, slash);
  const path = slash === -1 ? '' : rest.slice(slash + 1);
  const port = hostPort.match(/:(\d+|{{[^{}]+}})$/);
  if (port) { out.port = port[1]; hostPort = hostPort.slice(0, -port[0].length); }
  out.host = hostPort.includes('{{') ? [hostPort] : hostPort.split('.').filter(Boolean);
  if (path) out.path = path.split('/');
  const query = kvOut(params);
  if (query.length) out.query = query;
  const variable = pathVars.filter((v) => v.key).map((v) => ({ ...v }));
  if (variable.length) out.variable = variable;
  return out;
}

export function parseQuery(url) {
  const q = url.split('#')[0];
  const i = q.indexOf('?');
  if (i === -1) return [];
  return q.slice(i + 1).split('&').filter((p) => p !== '').map((p) => {
    const eq = p.indexOf('=');
    return { key: eq === -1 ? p : p.slice(0, eq), value: eq === -1 ? '' : p.slice(eq + 1), disabled: false, keepEq: eq !== -1 };
  });
}
export function withQuery(url, params) {
  const hashAt = url.indexOf('#');
  const hash = hashAt === -1 ? '' : url.slice(hashAt);
  const base = (hashAt === -1 ? url : url.slice(0, hashAt)).split('?')[0];
  const q = params.filter((p) => !p.disabled && (p.key || p.value)).map((p) => (p.value === '' && !p.keepEq ? p.key : `${p.key}=${p.value}`)).join('&');
  return base + (q ? '?' + q : '') + hash;
}

/** ":name" path segments (Postman path variables), never the ":port" after a host. */
function pathVarNames(url) {
  const path = String(url).split(/[?#]/)[0].replace(/^[a-z][\w+.-]*:\/\/[^/]*/i, '').replace(/^{{[^{}]+}}/, '');
  return [...path.matchAll(/\/:([A-Za-z_][\w-]*)/g)].map((m) => m[1]).filter((n, i, a) => a.indexOf(n) === i);
}
export function syncPathVars(url, existing = []) {
  return pathVarNames(url).map((key) => existing.find((v) => v.key === key) || { key, value: '' });
}
export function applyPathVars(url, pathVars, r) {
  const [beforeQ, ...rest] = String(url).split('?');
  const map = new Map((pathVars || []).filter((v) => v.key && v.value !== '').map((v) => [v.key, r(v.value)]));
  const swapped = beforeQ.replace(/(^[a-z][\w+.-]*:\/\/[^/]*|^{{[^{}]+}})?(.*)$/i, (m, origin = '', path) =>
    origin + path.replace(/\/:([A-Za-z_][\w-]*)/g, (mm, k) => (map.has(k) ? `/${encodeURIComponent(map.get(k))}` : mm)));
  return [swapped, ...rest].join('?');
}

export function blankEd() {
  return {
    name: 'Untitled request', method: 'GET', url: '', params: [], pathVars: [], headers: [],
    auth: { type: 'inherit' }, body: blankBody(), pre: '', test: '', docs: '',
  };
}
export function fromItem(item) {
  const req = typeof item.request === 'string' ? { url: item.request, method: 'GET' } : (item.request || {});
  const ed = blankEd();
  ed.name = String(item.name ?? '') || 'Untitled request';
  const method = String(req.method || 'GET').toUpperCase();
  ed.method = /^[A-Z]{1,16}$/.test(method) ? method : 'GET'; // imported files are untrusted: no "GET; rm -rf ~"
  const u = urlIn(req.url);
  ed.url = u.raw;
  const described = (typeof req.url === 'object' && req.url ? kvIn(req.url.query) : []).filter((q) => !q.disabled && q.description);
  ed.params = [...parseQuery(u.raw).map((p) => { const d = described.find((q) => q.key === p.key); return d ? { ...p, description: d.description } : p; }), ...u.disabled];
  ed.pathVars = syncPathVars(u.raw, u.pathVars);
  ed.headers = kvIn(req.header);
  ed.auth = authIn(req.auth);
  ed.body = bodyIn(req.body);
  ed.pre = scriptIn(item.event, 'prerequest');
  ed.test = scriptIn(item.event, 'test');
  ed.docs = docIn(req.description);
  return ed;
}
export function toItem(ed, orig = {}) {
  const origReq = orig.request && typeof orig.request === 'object' ? orig.request : {};
  const req = { ...origReq, method: ed.method, header: kvOut(ed.headers), url: urlOut(ed.url, ed.params, ed.pathVars || []) };
  const auth = authOut(ed.auth);
  if (auth) req.auth = auth; else delete req.auth;
  const body = bodyOut(ed.body);
  // keep fields ApiMan doesn't edit (options, disabled, ...) when the body type is unchanged
  if (body) req.body = origReq.body && origReq.body.mode === body.mode ? { ...origReq.body, ...body } : body; else delete req.body;
  if (ed.docs) req.description = ed.docs; else delete req.description;
  const item = { ...orig, id: orig.id || uid(), name: ed.name || 'Untitled request', request: req, response: orig.response || [] };
  const ev = scriptsOut(orig.event, ed.pre, ed.test);
  if (ev) item.event = ev; else delete item.event;
  return item;
}

/** A JSON-safe copy of an editor (File objects can't be stored). */
export function edForStorage(ed) {
  return JSON.parse(JSON.stringify(ed, (k, v) => (k === 'file' || k === 'fileObj' ? null : v)));
}

// ---------- collection tree helpers ----------
export function ensureIds(items, nested = false) {
  if (!nested) ensureIds.seen = new Set();
  let changed = false;
  for (let i = items.length - 1; i >= 0; i--) {   // drop null/garbage entries from hand-edited files
    if (!items[i] || typeof items[i] !== 'object') { items.splice(i, 1); changed = true; }
  }
  for (const it of items) {
    if (!it.id || typeof it.id !== 'string' || ensureIds.seen.has(it.id)) { it.id = uid(); changed = true; } // duplicates would open/save the wrong item
    ensureIds.seen.add(it.id);
    if (it.name != null && typeof it.name !== 'string') { it.name = String(it.name); changed = true; }
    if (Array.isArray(it.item)) changed = ensureIds(it.item, true) || changed;
  }
  return changed;
}
ensureIds.seen = new Set();
export function locate(col, id) {
  const walk = (items, parents) => {
    for (let i = 0; i < items.length; i++) {
      const it = items[i];
      if (it.id === id) return { item: it, parents, list: items, index: i };
      if (Array.isArray(it.item)) { const r = walk(it.item, [...parents, it]); if (r) return r; }
    }
    return null;
  };
  return col ? walk(col.item, []) : null;
}
export function eachRequest(items, fn, parents = [], onFolders = null) {
  for (const it of items) {
    if (Array.isArray(it.item)) { if (onFolders) onFolders([it]); eachRequest(it.item, fn, [...parents, it], onFolders); } else fn(it, parents);
  }
}
export function countRequests(items) { let n = 0; eachRequest(items, () => n++); return n; }
export const isFolder = (it) => Array.isArray(it.item);
export const itemMethod = (it) => String((it.request && typeof it.request === 'object' && it.request.method) || 'GET').toUpperCase();
