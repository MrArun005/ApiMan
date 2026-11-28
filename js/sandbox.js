// Script sandbox: pre-request and test scripts run in a network-less worker inside a sandboxed iframe.
import { h } from './dom.js';
import { METHODS } from './util.js';

// =====================================================================================================
// Script sandbox
//   Scripts (often from imported collections you didn't write) run in a Web Worker started inside a
//   sandboxed iframe whose Content-Security-Policy is default-src 'none':
//     - opaque origin: no access to ApiMan's storage, cookies, IndexedDB or the page
//     - CSP: no fetch/XHR/WebSocket/images, so nothing can be sent anywhere
//     - worker: runs off the main thread and is terminated after a time limit (infinite loops can't hang the app)
// =====================================================================================================
const SCRIPT_TIMEOUT_MS = 5000;

const SCRIPT_MAX_MS = 60000; // hard cap per script run, including time spent waiting for pm.sendRequest replies
export const SEND_MAX = 10; // pm.sendRequest calls per script run
export const SEND_TIMEOUT_MS = 30000; // per pm.sendRequest call

const PM_WORKER = String.raw`
'use strict';
let started = false;
const sendWaiters = new Map(); // pm.sendRequest id -> settle(reply)
self.onmessage = async (e) => {
  if (started) {
    // later messages are pm.sendRequest replies, relayed by the sandbox frame from the app window
    const r = e.data && e.data.sendResult;
    const settle = r && sendWaiters.get(r.id);
    if (settle) { sendWaiters.delete(r.id); settle(r); }
    return;
  }
  started = true;
  const { code, ctx } = e.data;
  // Self-check: the CSP inherited from the sandbox frame must block loading code/data from anywhere.
  // If this browser doesn't enforce it, scripts could reach the network, so refuse to run them.
  let isolated = false;
  try { importScripts('data:text/javascript,void 0'); } catch (_) { isolated = true; }
  if (!isolated) { postMessage({ fatal: 'Scripts are disabled: this browser does not isolate the script sandbox from the network.' }); return; }
  const logs = [], tests = [], pending = [];
  const show = (v) => { if (typeof v === 'string') return v; try { return JSON.stringify(v); } catch (_) { return String(v); } };
  const cons = {};
  for (const level of ['log', 'info', 'warn', 'error', 'debug']) cons[level] = (...a) => { if (logs.length < 500) logs.push({ level, text: a.map(show).join(' ').slice(0, 5000) }); };

  const V = ctx.vars;
  const str = (v) => (v == null ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v));
  const VAR_RE = /{{\s*([^{}]+?)\s*}}/g;
  // Postman's precedence: local > iteration data > environment > collection > globals
  const all = () => Object.assign({}, V.globals, V.collection, V.environment, V.data || {}, V.local);
  const own = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
  const replaceIn = (s) => String(s).replace(VAR_RE, (m, k) => { const a = all(); return own(a, k) ? a[k] : m; });
  const scope = (o, extra) => Object.assign({
    get: (k) => o[k], set: (k, v) => { o[k] = str(v); }, unset: (k) => { delete o[k]; }, has: (k) => own(o, k),
    clear: () => { for (const k of Object.keys(o)) delete o[k]; }, toObject: () => Object.assign({}, o), replaceIn,
  }, extra || {});

  // ---------- chai-style expect (the subset Postman collections use) ----------
  const sortKeys = (v) => Array.isArray(v) ? v.map(sortKeys) : v && typeof v === 'object' ? Object.keys(v).sort().reduce((o, k) => (o[k] = sortKeys(v[k]), o), {}) : v;
  const deepEq = (a, b) => JSON.stringify(sortKeys(a)) === JSON.stringify(sortKeys(b));
  function expect(actual, label) {
    let neg = false, deep = false;
    const pre = label ? label + ': ' : '';
    const check = (ok, msg) => { if (neg ? ok : !ok) throw new Error(pre + 'expected ' + show(actual) + (neg ? ' not ' : ' ') + msg); return api; };
    const typeOf = (v) => v === null ? 'null' : Array.isArray(v) ? 'array' : typeof v;
    const api = {
      equal: (v) => check(deep ? deepEq(actual, v) : actual === v, 'to equal ' + show(v)),
      eql: (v) => check(deepEq(actual, v), 'to deeply equal ' + show(v)),
      a: (t) => check(typeOf(actual) === String(t).toLowerCase(), 'to be a ' + t),
      include: (v) => check(
        typeof actual === 'string' ? actual.includes(v)
          : Array.isArray(actual) ? actual.some((x) => deepEq(x, v))
          : actual && typeof actual === 'object' && v && typeof v === 'object' ? Object.keys(v).every((k) => deepEq(actual[k], v[k]))
          : false, 'to include ' + show(v)),
      property: (k, ...val) => {
        const has = actual != null && Object.prototype.hasOwnProperty.call(Object(actual), k);
        check(val.length ? has && deepEq(actual[k], val[0]) : has, 'to have property ' + show(k) + (val.length ? ' of ' + show(val[0]) : ''));
        if (has && !neg) actual = actual[k];
        return api;
      },
      lengthOf: (n) => check(actual != null && actual.length === n, 'to have length ' + n),
      above: (n) => check(actual > n, 'to be above ' + n),
      below: (n) => check(actual < n, 'to be below ' + n),
      least: (n) => check(actual >= n, 'to be at least ' + n),
      most: (n) => check(actual <= n, 'to be at most ' + n),
      within: (a, b) => check(actual >= a && actual <= b, 'to be within ' + a + '..' + b),
      oneOf: (list) => check(list.some((x) => deepEq(x, actual)), 'to be one of ' + show(list)),
      match: (re) => check(re.test(String(actual)), 'to match ' + re),
      keys: (...k) => { const ks = k.flat(); return check(actual && ks.every((x) => x in actual), 'to have keys ' + show(ks)); },
      members: (list) => check(Array.isArray(actual) && list.length === actual.length && list.every((x) => actual.some((y) => deepEq(x, y))), 'to have members ' + show(list)),
      satisfy: (fn) => check(!!fn(actual), 'to satisfy the given function'),
    };
    Object.assign(api, { equals: api.equal, eq: api.equal, eqls: api.eql, an: api.a, includes: api.include, contain: api.include, contains: api.include,
      length: api.lengthOf, gt: api.above, greaterThan: api.above, lt: api.below, lessThan: api.below, gte: api.least, lte: api.most, haveOwnProperty: api.property });
    const chain = ['to', 'be', 'been', 'is', 'that', 'which', 'and', 'has', 'have', 'with', 'at', 'of', 'same', 'does', 'still', 'also'];
    for (const w of chain) Object.defineProperty(api, w, { get: () => api });
    Object.defineProperty(api, 'not', { get: () => { neg = !neg; return api; } });
    Object.defineProperty(api, 'deep', { get: () => { deep = true; return api; } });
    const flag = (name, test, msg) => Object.defineProperty(api, name, { get: () => check(test(actual), msg) });
    flag('ok', (v) => !!v, 'to be truthy');
    flag('true', (v) => v === true, 'to be true');
    flag('false', (v) => v === false, 'to be false');
    flag('null', (v) => v === null, 'to be null');
    flag('undefined', (v) => v === undefined, 'to be undefined');
    flag('exist', (v) => v != null, 'to exist');
    flag('NaN', (v) => Number.isNaN(v), 'to be NaN');
    flag('empty', (v) => v != null && (typeof v === 'string' || Array.isArray(v) ? v.length === 0 : typeof v === 'object' ? Object.keys(v).length === 0 : false), 'to be empty');
    return api;
  }

  // ---------- request (pre-request scripts may change it) ----------
  const req = ctx.request;
  const headerApi = {
    add: (h) => { if (h && h.key) req.headers.push([String(h.key), str(h.value)]); },
    upsert: (h) => { if (!h || !h.key) return; headerApi.remove(h.key); req.headers.push([String(h.key), str(h.value)]); },
    remove: (k) => { req.headers = req.headers.filter(([x]) => x.toLowerCase() !== String(k).toLowerCase()); },
    get: (k) => { const f = req.headers.find(([x]) => x.toLowerCase() === String(k).toLowerCase()); return f ? f[1] : undefined; },
    has: (k) => headerApi.get(k) !== undefined,
    toObject: () => Object.fromEntries(req.headers),
    all: () => req.headers.map(([key, value]) => ({ key, value })),
  };
  const request = {
    get method() { return req.method; }, set method(v) { req.method = String(v).toUpperCase(); },
    get url() { return { toString: () => req.url, update: (u) => { req.url = String(u); } }; },
    set url(v) { req.url = String(v); },
    headers: headerApi,
    get body() { return { raw: req.body, toString: () => req.body || '' }; },
  };

  // ---------- response (test scripts) ----------
  let response;
  if (ctx.response) {
    const r = ctx.response;
    let parsed, parsedOk = false;
    const json = () => { if (!parsedOk) { parsed = JSON.parse(r.body); parsedOk = true; } return parsed; };
    const hget = (k) => { const f = r.headers.find(([x]) => x.toLowerCase() === String(k).toLowerCase()); return f ? f[1] : undefined; };
    const rexpect = (cond, msg) => { if (!cond) throw new Error(msg); };
    const to = {
      have: {
        status: (c) => typeof c === 'number' ? rexpect(r.code === c, 'expected response to have status code ' + c + ' but got ' + r.code)
          : rexpect(String(r.status).toLowerCase() === String(c).toLowerCase(), 'expected response to have status reason ' + show(c) + ' but got ' + show(r.status)),
        header: (k, v) => { const got = hget(k); rexpect(got !== undefined, 'expected response to have header ' + k); if (v !== undefined) rexpect(got === v, 'expected header ' + k + ' to be ' + show(v) + ' but got ' + show(got)); },
        body: (s) => rexpect(s === undefined ? !!r.body : String(r.body).includes(s), s === undefined ? 'expected response to have a body' : 'expected response body to include ' + show(s)),
        jsonBody: (path, val) => {
          let v; try { v = json(); } catch (_) { throw new Error('expected response body to be valid JSON'); }
          if (path === undefined) return;
          for (const p of String(path).split('.')) { v = v == null ? undefined : v[p]; }
          rexpect(arguments.length < 2 ? v !== undefined : deepEq(v, val), 'expected JSON body to have ' + path + (val !== undefined ? ' = ' + show(val) : ''));
        },
        responseTime: { below: (ms) => rexpect(r.responseTime < ms, 'expected response time below ' + ms + ' ms but was ' + r.responseTime) },
      },
      be: {},
    };
    const beFlag = (name, test, msg) => Object.defineProperty(to.be, name, { get: () => rexpect(test(r.code), 'expected response ' + msg + ' but got status ' + r.code) });
    beFlag('ok', (c) => c === 200, 'to be ok (200)');
    beFlag('success', (c) => c >= 200 && c < 300, 'to be success (2xx)');
    beFlag('redirection', (c) => c >= 300 && c < 400, 'to be a redirection (3xx)');
    beFlag('clientError', (c) => c >= 400 && c < 500, 'to be a client error (4xx)');
    beFlag('serverError', (c) => c >= 500, 'to be a server error (5xx)');
    beFlag('error', (c) => c >= 400, 'to be an error');
    beFlag('notFound', (c) => c === 404, 'to be not found (404)');
    beFlag('unauthorized', (c) => c === 401, 'to be unauthorized (401)');
    beFlag('forbidden', (c) => c === 403, 'to be forbidden (403)');
    beFlag('created', (c) => c === 201, 'to be created (201)');
    beFlag('accepted', (c) => c === 202, 'to be accepted (202)');
    beFlag('badRequest', (c) => c === 400, 'to be a bad request (400)');
    Object.defineProperty(to.be, 'json', { get: () => { try { json(); } catch (_) { throw new Error('expected response body to be JSON'); } } });
    to.not = { have: { status: (c) => rexpect(r.code !== c, 'expected response not to have status ' + c) } };
    response = {
      code: r.code, status: r.status, responseTime: r.responseTime, responseSize: r.size,
      headers: { get: hget, has: (k) => hget(k) !== undefined, toObject: () => Object.fromEntries(r.headers), all: () => r.headers.map(([key, value]) => ({ key, value })) },
      text: () => r.body, json, to,
    };
  }

  // ---------- pm.sendRequest ----------
  // The worker has no network. It only describes the request; the app window decides whether and where it
  // may go (destination, limits, no auth/cookies added) and sends it. Nothing here is a safety check.
  let sendSeq = 0;
  const asyncErrors = [];
  const urlText = (u) => u == null ? '' : typeof u === 'string' ? u : typeof u.raw === 'string' ? u.raw : String(u);
  const toSpec = (rq) => {
    const o = typeof rq === 'string' ? { url: rq } : rq && typeof rq === 'object' ? rq : {};
    const headers = [];
    const hd = o.header !== undefined ? o.header : o.headers;
    if (Array.isArray(hd)) { for (const x of hd) if (x && x.key && !x.disabled) headers.push([replaceIn(x.key), replaceIn(str(x.value))]); }
    else if (hd && typeof hd === 'object') { for (const k of Object.keys(hd)) headers.push([replaceIn(k), replaceIn(str(hd[k]))]); }
    const hasH = (n) => headers.some((p) => p[0].toLowerCase() === n);
    let body = null;
    const b = o.body;
    if (typeof b === 'string') body = replaceIn(b);
    else if (b && typeof b === 'object') {
      if (b.mode === 'raw' || (b.mode == null && b.raw != null)) {
        body = replaceIn(str(b.raw));
        const lang = b.options && b.options.raw && String(b.options.raw.language || '').toLowerCase();
        if (lang === 'json' && !hasH('content-type')) headers.push(['Content-Type', 'application/json']);
      } else if (b.mode === 'urlencoded') {
        const rows = Array.isArray(b.urlencoded) ? b.urlencoded : Object.keys(b.urlencoded || {}).map((key) => ({ key, value: b.urlencoded[key] }));
        body = new URLSearchParams(rows.filter((x) => x && x.key && !x.disabled).map((x) => [replaceIn(x.key), replaceIn(str(x.value))])).toString();
        if (!hasH('content-type')) headers.push(['Content-Type', 'application/x-www-form-urlencoded']);
      } else if (b.mode) throw new Error('pm.sendRequest: body mode "' + b.mode + '" is not supported (use raw or urlencoded).');
    }
    return { method: String(o.method || 'GET').toUpperCase(), url: replaceIn(urlText(o.url)).trim(), headers, body };
  };
  const toResponse = (r) => {
    const hs = (Array.isArray(r.headers) ? r.headers : []).map((p) => ({ key: String(p[0]), value: String(p[1]) }));
    const find = (k) => { const f = hs.find((x) => x.key.toLowerCase() === String(k).toLowerCase()); return f ? f.value : undefined; };
    Object.assign(hs, { get: find, has: (k) => find(k) !== undefined, toObject: () => Object.fromEntries(hs.map((x) => [x.key, x.value])), all: () => hs.slice() });
    let parsed, parsedOk = false;
    const body = r.body == null ? '' : String(r.body);
    return {
      code: r.code, status: r.status, headers: hs, responseTime: r.responseTime, responseSize: r.size,
      text: () => body, json: () => { if (!parsedOk) { parsed = JSON.parse(body); parsedOk = true; } return parsed; },
    };
  };
  function sendRequest(rq, cb) {
    const p = new Promise((resolve, reject) => {
      const spec = toSpec(rq); // a bad body mode rejects
      const id = ++sendSeq;
      sendWaiters.set(id, (m) => (m.error ? reject(new Error(String(m.error))) : resolve(toResponse(m.response || {}))));
      postMessage({ sendRequest: { id, spec } });
    });
    if (typeof cb === 'function') {
      // Postman style: callback(err, res). The script stays alive until the callback has run.
      pending.push(p.then((res) => cb(null, res), (err) => cb(err)).catch((err) => { asyncErrors.push(err); }));
      return undefined;
    }
    pending.push(p.catch(() => {})); // keep the script alive until the reply; the caller handles rejection
    return p;
  }

  // ---------- iteration data (read-only: the row of the Runner's data file for this iteration) ----------
  const rowData = ctx.iterationData && typeof ctx.iterationData === 'object' ? ctx.iterationData : {};
  const iterationData = {
    get: (k) => rowData[k], has: (k) => own(rowData, k), toObject: () => Object.assign({}, rowData), toJSON: () => Object.assign({}, rowData), replaceIn,
  };

  // ---------- flow control (used by the Runner; a single Send ignores setNextRequest) ----------
  let next = null, skip = false;
  const setNextRequest = (x) => { next = { to: x == null ? null : typeof x === 'object' && x.id != null ? String(x.id) : String(x) }; };
  const execution = {
    setNextRequest,
    skipRequest: () => { if (ctx.info && ctx.info.eventName === 'prerequest') skip = true; else cons.warn('pm.execution.skipRequest() only works in a pre-request script.'); },
  };

  const pm = {
    environment: scope(V.environment, { name: ctx.envName }),
    collectionVariables: scope(V.collection),
    globals: scope(V.globals),
    variables: {
      get: (k) => { const a = all(); return a[k]; }, set: (k, v) => { V.local[k] = str(v); }, unset: (k) => { delete V.local[k]; },
      has: (k) => own(all(), k), toObject: all, replaceIn,
    },
    iterationData, execution,
    request, response,
    cookies: (() => { // pm.cookies, read-only like Postman's: get, has, toObject, all
      const list = Array.isArray(ctx.cookies) ? ctx.cookies.map((c) => ({ ...c })) : [];
      const find = (n) => list.find((c) => c.name === String(n));
      return { get: (n) => (find(n) || {}).value, has: (n) => !!find(n), toObject: () => Object.fromEntries(list.map((c) => [c.name, c.value])), all: () => list.map((c) => ({ ...c })), count: () => list.length };
    })(),
    info: ctx.info,
    expect,
    test: (name, fn) => {
      const done = (ok, err) => tests.push({ name: String(name), passed: ok, error: err ? String(err && err.message || err) : '' });
      try {
        const r = fn && fn();
        if (r && typeof r.then === 'function') pending.push(r.then(() => done(true), (err) => done(false, err)));
        else done(true);
      } catch (err) { done(false, err); }
    },
    sendRequest,
  };
  pm.test.skip = (name) => tests.push({ name: String(name), passed: null, error: 'skipped' });

  const legacyTests = {};
  const postman = {
    setEnvironmentVariable: pm.environment.set, getEnvironmentVariable: pm.environment.get, clearEnvironmentVariable: pm.environment.unset,
    setGlobalVariable: pm.globals.set, getGlobalVariable: pm.globals.get, clearGlobalVariable: pm.globals.unset,
    setNextRequest,
  };
  const req2 = (m) => { throw new Error("require('" + m + "') isn't available in ApiMan scripts."); };

  let error = '';
  try {
    // an async function, so scripts can use top-level await (await pm.sendRequest(...)), as in Postman
    const AsyncFunction = (async () => {}).constructor;
    const fn = new AsyncFunction('pm', 'console', 'postman', 'tests', 'responseBody', 'responseCode', 'responseTime', 'require', '"use strict";\n' + code);
    const r = fn(pm, cons, postman, legacyTests, ctx.response ? ctx.response.body : undefined,
      ctx.response ? { code: ctx.response.code, name: ctx.response.status } : undefined, ctx.response ? ctx.response.responseTime : undefined, req2);
    if (r && typeof r.then === 'function') await r;
    // callbacks may start more requests or async tests, so wait until nothing is left
    while (pending.length) await Promise.all(pending.splice(0));
    if (asyncErrors.length) throw asyncErrors[0];
  } catch (err) {
    error = String(err && err.message || err);
  }
  for (const [name, ok] of Object.entries(legacyTests)) tests.push({ name, passed: !!ok, error: ok ? '' : 'failed' });
  postMessage({ vars: V, request: req, tests, logs, error, next, skip });
};`;

const SANDBOX_FRAME = `<!doctype html><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; worker-src data:">
<script>
// The script's time budget runs only while no pm.sendRequest is waiting for the app window's reply.
// (The app window separately caps each request and the whole run, so waiting can't go on forever.)
let w = null, started = false, inflight = 0, left = 0, since = 0, timer = null, limitS = 0;
const stop = (msg) => { clearTimeout(timer); timer = null; if (w) { w.terminate(); w = null; } if (msg) parent.postMessage(msg, '*'); };
const pause = () => { if (timer) { clearTimeout(timer); timer = null; left -= Date.now() - since; } };
const resume = () => { if (!timer && w) { since = Date.now(); timer = setTimeout(() => stop({ fatal: 'Script stopped after ' + limitS + ' s (possible infinite loop).' }), Math.max(0, left)); } };
onmessage = (e) => {
  if (e.source !== parent) return;
  const d = e.data || {};
  if (d.sendResult) { if (w) { inflight = Math.max(0, inflight - 1); w.postMessage({ sendResult: d.sendResult }); if (!inflight) resume(); } return; }
  if (d.kill) { stop(null); return; }
  if (started) return;
  started = true;
  const { workerSrc, code, ctx, timeoutMs } = d;
  try { w = new Worker('data:text/javascript,' + encodeURIComponent(workerSrc)); }
  catch (err) { parent.postMessage({ fatal: 'Could not start the script sandbox: ' + err.message }, '*'); return; }
  left = timeoutMs; limitS = timeoutMs / 1000;
  resume();
  w.onmessage = (m) => {
    const x = m.data;
    if (x && x.sendRequest) { inflight++; pause(); parent.postMessage({ sendRequest: x.sendRequest }, '*'); return; }
    stop(x);
  };
  w.onerror = (m) => { stop({ fatal: 'Script error: ' + m.message }); m.preventDefault(); };
  w.postMessage({ code, ctx });
};
<\/script>`;

const cleanStrMap = (o) => Object.fromEntries(Object.entries(o && typeof o === 'object' ? o : {})
  .filter(([k]) => typeof k === 'string' && k.length < 300).map(([k, v]) => [k, String(v ?? '').slice(0, 100000)]));

/** Runs one script in the sandbox. Everything coming back is treated as untrusted data. */
/** A timeout that can be paused (it only counts while running). */
function pausableTimer(ms, fn) {
  let left = ms, since = 0, t = null;
  return {
    run() { if (!t && left !== null) { since = Date.now(); t = setTimeout(fn, Math.max(0, left)); } },
    pause() { if (t) { clearTimeout(t); t = null; left -= Date.now() - since; } },
    stop() { clearTimeout(t); t = null; left = null; },
  };
}

/**
 * Runs one script in the sandbox. Everything coming back is treated as untrusted data.
 * onSendRequest(spec, { waitForUser }) answers pm.sendRequest calls ({ response } or { error }); without it they fail.
 * Limits enforced here, in the app window: SEND_MAX calls per run, SCRIPT_MAX_MS per run (time spent asking
 * the user doesn't count), and the fallback timer, which like the frame's budget pauses while a request is out.
 */
export function runScript(code, ctx, { onSendRequest = null } = {}) {
  return new Promise((resolve) => {
    const frame = h('iframe', { sandbox: 'allow-scripts', hidden: true, title: 'script sandbox' });
    frame.srcdoc = SANDBOX_FRAME;
    let done = false;
    let sendCount = 0, inflight = 0;
    const runCtrl = new AbortController(); // aborted when the script ends: its requests still out are cancelled
    const fallback = pausableTimer(SCRIPT_TIMEOUT_MS + 2000, () => finish({ fatal: 'Script sandbox did not respond.' }));
    const hardCap = pausableTimer(SCRIPT_MAX_MS, () => finish({ fatal: `Script stopped after ${SCRIPT_MAX_MS / 1000} s in total (including time waiting for pm.sendRequest).` }));
    const waitForUser = async (fn) => { hardCap.pause(); try { return await fn(); } finally { if (!done) hardCap.run(); } };
    const onSend = async (msg) => {
      const id = msg && (typeof msg.id === 'number' || typeof msg.id === 'string') ? msg.id : null;
      inflight++;
      fallback.pause();
      let reply;
      try {
        // the handler logs the call; with overLimit it must refuse without sending
        const overLimit = ++sendCount > SEND_MAX;
        if (!onSendRequest) reply = { error: 'pm.sendRequest is not available here.' };
        else reply = await onSendRequest(msg && msg.spec, { waitForUser, overLimit, runSignal: runCtrl.signal });
      } catch (e) { reply = { error: `pm.sendRequest failed: ${e.message}` }; }
      inflight--;
      if (done) return;
      if (!inflight) fallback.run();
      frame.contentWindow.postMessage({ sendResult: { id, error: reply.error ? String(reply.error) : '', response: reply.error ? null : reply.response } }, '*');
    };
    const finish = (data) => {
      if (done) return;
      done = true;
      fallback.stop();
      hardCap.stop();
      runCtrl.abort();
      window.removeEventListener('message', onMsg);
      try { frame.contentWindow.postMessage({ kill: true }, '*'); } catch { /* already gone */ }
      frame.remove();
      if (!data || data.fatal) {
        resolve({ vars: ctx.vars, request: ctx.request, tests: [], logs: [], error: (data && String(data.fatal)) || 'Script sandbox failed.' });
        return;
      }
      const vars = data.vars || {};
      const rq = data.request && typeof data.request === 'object' ? data.request : ctx.request;
      resolve({
        // iteration data comes from the app (the user's data file), never back from the script
        vars: { globals: cleanStrMap(vars.globals), collection: cleanStrMap(vars.collection), environment: cleanStrMap(vars.environment), local: cleanStrMap(vars.local), data: cleanStrMap(ctx.vars.data) },
        request: {
          method: METHODS.includes(String(rq.method).toUpperCase()) ? String(rq.method).toUpperCase() : ctx.request.method,
          url: String(rq.url ?? ctx.request.url),
          headers: (Array.isArray(rq.headers) ? rq.headers : []).filter((p) => Array.isArray(p) && p.length === 2).map(([k, v]) => [String(k), String(v)]),
          body: ctx.request.body,
        },
        tests: (Array.isArray(data.tests) ? data.tests : []).slice(0, 1000).map((t) => ({
          name: String(t && t.name || 'Unnamed test').slice(0, 500), passed: t && t.passed === null ? null : !!(t && t.passed), error: String(t && t.error || '').slice(0, 2000),
        })),
        logs: (Array.isArray(data.logs) ? data.logs : []).slice(0, 500).map((l) => ({
          level: ['log', 'info', 'warn', 'error', 'debug'].includes(l && l.level) ? l.level : 'log', text: String(l && l.text || ''),
        })),
        error: String(data.error || ''),
        next: data.next && typeof data.next === 'object' ? { to: data.next.to == null ? null : String(data.next.to).slice(0, 500) } : null,
        skip: data.skip === true,
      });
    };
    const onMsg = (e) => {
      if (e.source !== frame.contentWindow || done) return;
      if (e.data && typeof e.data === 'object' && e.data.sendRequest) onSend(e.data.sendRequest); // a request, not the result
      else finish(e.data);
    };
    window.addEventListener('message', onMsg);
    frame.addEventListener('load', () => frame.contentWindow.postMessage({ workerSrc: PM_WORKER, code, ctx, timeoutMs: SCRIPT_TIMEOUT_MS }, '*'));
    fallback.run();
    hardCap.run();
    document.body.append(frame);
  });
}
