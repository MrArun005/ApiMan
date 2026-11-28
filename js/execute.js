// Executing a request: scripts, variables, auth, body, send, tests, persisting variable changes.
import { fmtMs, fmtSize, isLocalHost, parseCookies, uid } from './util.js';
import { GLOBALS_ID, backend, scopesFor, state } from './state.js';
import { authIn, authOut, eachRequest, locate, scriptIn, urlIn } from './model.js';
import { VAR_RE, colObj, envObj, merged, resolve, unresolved } from './vars.js';
import { SEND_MAX, SEND_TIMEOUT_MS, runScript } from './sandbox.js';
import { buildWire, originOf, requestSnapshot } from './wire.js';
import { oauthToken } from './oauth.js';
import { ensureGlobals, mutateDoc } from './data.js';
import { withCol } from './sidebar.js';
import { dataRowVars } from './rundata.js';

// =====================================================================================================
// Executing a request: scripts -> variables -> auth -> body -> send -> tests -> persist
// =====================================================================================================
export function effectiveAuth(ed, cid, itemId) {
  if (ed.auth.type !== 'inherit') return { auth: ed.auth, from: 'this request' };
  const col = cid && state.cols[cid];
  const loc = col && itemId ? locate(col, itemId) : null;
  for (const f of [...(loc ? loc.parents : [])].reverse()) {
    if (f.auth) return { auth: authIn(f.auth), from: `folder "${f.name}"` };
  }
  if (col && col.auth) return { auth: authIn(col.auth), from: 'the collection' };
  return { auth: { type: 'noauth' }, from: col ? 'the collection (no auth set)' : null };
}

function scriptChain(cid, itemId, ed, listen) {
  const col = cid && state.cols[cid];
  const loc = col && itemId ? locate(col, itemId) : null;
  const out = [];
  if (col) out.push({ src: 'collection', code: scriptIn(col.event, listen) });
  for (const f of loc ? loc.parents : []) out.push({ src: `folder ${f.name}`, code: scriptIn(f.event, listen) });
  out.push({ src: 'request', code: listen === 'prerequest' ? ed.pre : ed.test });
  return out.filter((s) => s.code.trim());
}

/** Write script-made variable changes back to the environment / collection / globals. */
async function persistScopes(cid, before, after, logs, envId = state.activeEnv) {
  const sync = (values, b, a, mk) => {
    let changed = false;
    for (const [k, v] of Object.entries(a)) {
      if (b[k] === v) continue;
      const entry = values.find((x) => x.key === k);
      if (entry) { entry.value = v; if ('enabled' in entry) entry.enabled = true; delete entry.disabled; } else values.push(mk(k, v));
      changed = true;
    }
    for (const k of Object.keys(b)) {
      if (!Object.hasOwn(a, k)) { const i = values.findIndex((x) => x.key === k); if (i !== -1) { values.splice(i, 1); changed = true; } }
    }
    return changed;
  };
  const envMk = (key, value) => ({ key, value, type: 'default', enabled: true });

  if (envId && state.envs[envId]) {
    await mutateDoc('environments', envId, (doc) => sync(doc.values, before.environment, after.environment, envMk));
  } else if (JSON.stringify(before.environment) !== JSON.stringify(after.environment)) {
    logs.push({ level: 'warn', text: 'pm.environment changes were ignored because no environment is selected.', src: 'ApiMan' });
  }
  if (JSON.stringify(before.globals) !== JSON.stringify(after.globals)) {
    await ensureGlobals();
    await mutateDoc('environments', GLOBALS_ID, (doc) => sync(doc.values, before.globals, after.globals, envMk));
  }
  const col = cid && state.cols[cid];
  if (col) {
    await mutateDoc('collections', cid, (doc) => { doc.variable = doc.variable || []; return sync(doc.variable, before.collection, after.collection, (key, value) => ({ key, value })); });
  } else if (JSON.stringify(before.collection) !== JSON.stringify(after.collection)) {
    logs.push({ level: 'warn', text: 'pm.collectionVariables changes were ignored: save this request into a collection first.', src: 'ApiMan' });
  }
}
const approvedOrigins = new Set(); // "itemKey -> origin" pairs the user allowed this session

// =====================================================================================================
// pm.sendRequest, performed here in the app window on a script's behalf (the sandbox has no network).
//   - destination: the origin of the request being run or of any saved request in its collection, resolved
//     with the saved (trusted) variables; anything else is asked once per origin per collection (Send) or
//     refused (Runner, CLI: no one to ask). A Host header counts as a destination too.
//   - only what the script set is sent: no auth, cookies or variables are added; redirects aren't followed
//   - at most SEND_MAX calls per script run, SEND_TIMEOUT_MS each; every call is logged in the Console
// =====================================================================================================
const sendApprovals = new Set(); // "collection -> origin" pairs the user allowed for pm.sendRequest this session
let sendAskChain = Promise.resolve(); // one question at a time, so a second call can reuse the first answer

/** Origins a collection's own requests use, resolved with the saved variables. */
async function collectionOrigins(cid, trusted) {
  const out = new Set();
  const col = cid && (state.cols[cid] || await withCol(cid).catch(() => null));
  if (col) eachRequest(col.item || [], (it) => { const o = originOf(resolve(urlIn(it.request && typeof it.request === 'object' ? it.request.url : it.request).raw, trusted)); if (o) out.add(o); });
  return out;
}

const SEND_TOKEN = /^[!#$%&'*+.^_`|~0-9A-Za-z-]+$/; // a valid header name
async function scriptSendRequest(spec, { overLimit, waitForUser, runSignal }, c) {
  // c: { scope (approval key), allowed() -> Set of origins, ask, signal, log(entry), src }; runSignal aborts when the script ends
  const s = spec && typeof spec === 'object' ? spec : {};
  const method = String(s.method ?? 'GET').toUpperCase().slice(0, 20);
  let url = String(s.url ?? '').trim();
  if (url && !/^[a-z][\w+.-]*:\/\//i.test(url)) url = 'http://' + url;
  const label = `${method} ${url || '(no URL)'}`;
  const started = performance.now();
  // logged when the call starts (so the Console keeps calls in order, and shows ones the script didn't wait for), filled in at the end
  const entry = { level: 'warn', text: `${label} → no reply: the script ended first`, src: c.src };
  c.log(entry);
  const fail = (msg, level = 'error', what = 'not sent') => {
    if (!(runSignal && runSignal.aborted)) Object.assign(entry, { level, text: `${label} → ${what}: ${msg}` }); // else: "the script ended first"
    return { error: `pm.sendRequest: ${msg}` };
  };
  const ended = () => (c.signal && c.signal.aborted) || (runSignal && runSignal.aborted);

  if (overLimit) return fail(`a script can make at most ${SEND_MAX} requests per run.`);
  if (!/^[A-Z]{1,16}$/.test(method)) return fail(`"${method}" isn't a valid HTTP method.`);
  if (url.length > 16000) return fail('the URL is too long.');
  let target;
  try { target = new URL(url); } catch { return fail(`"${url}" isn't a valid URL.`); }
  if (!['http:', 'https:'].includes(target.protocol)) return fail(`only http:// and https:// URLs can be requested, not ${target.protocol}//.`);
  const rawHeaders = Array.isArray(s.headers) ? s.headers : [];
  if (rawHeaders.length > 100) return fail('too many headers.');
  const headers = rawHeaders.filter((p) => Array.isArray(p) && p.length === 2).map(([k, v]) => [String(k).trim(), String(v)]).filter(([k]) => k);
  const badName = headers.find(([k, v]) => !SEND_TOKEN.test(k) || /[\r\n\0]/.test(v) || v.length > 16000);
  if (badName) return fail(`invalid header "${badName[0].slice(0, 100)}".`);
  const body = s.body == null ? null : String(s.body);
  if (body && body.length > 10 * 1024 * 1024) return fail('the body is larger than 10 MB.');
  const missing = unresolved([url, ...headers.flat(), body || '']);
  if (missing.length) return fail(`unknown variable${missing.length > 1 ? 's' : ''} ${missing.map((v) => `{{${v}}}`).join(', ')}.`);

  // Destination: the URL's origin, and the site a Host header would pick on a shared server.
  const hostHeader = ((headers.filter(([k]) => k.toLowerCase() === 'host').pop() || [])[1] || '').trim();
  const hostOrigin = hostHeader ? originOf(`${target.protocol}//${hostHeader}`) : null;
  if (hostHeader && !hostOrigin) return fail(`invalid Host header "${hostHeader.slice(0, 200)}".`);
  const allowed = await c.allowed();
  for (const origin of new Set([target.origin, hostOrigin].filter(Boolean))) {
    const key = `${c.scope} -> ${origin}`;
    if (allowed.has(origin) || sendApprovals.has(key)) continue;
    if (!c.ask) {
      return fail(`${origin} isn't a server this collection's requests use, so a script can't send to it during a run. Send the request on its own to approve it.`, 'warn');
    }
    const shown = `${method} ${target.href}${hostOrigin && hostOrigin !== target.origin ? `\n  Host: ${hostHeader}` : ''}`;
    const ok = await waitForUser(() => {
      const turn = sendAskChain.then(() => sendApprovals.has(key) || c.ask(
        `A script wants to send a request to a server that this collection's requests don't use:\n\n  ${shown}\n\n`
        + `It goes without your auth or cookies, with ${headers.length ? `only the headers the script set (${headers.map(([k]) => k).join(', ')})` : 'no headers'}`
        + `${body ? ` and a ${fmtSize(new Blob([body]).size)} body` : ''}. Allow scripts in this collection to send requests to ${origin} until you close ApiMan? `
        + 'Only allow this if you trust the scripts in this collection.', 'Allow a script to send a request?'));
      sendAskChain = turn.catch(() => {});
      return turn;
    });
    if (!ok) return fail(`you declined requests to ${origin}.`, 'warn');
    sendApprovals.add(key);
  }
  if (ended()) return fail('the request or the script was stopped.');

  if (target.protocol === 'http:' && !isLocalHost(target.hostname)) {
    c.log({ level: 'warn', text: `pm.sendRequest to ${target.host} uses plain HTTP, so anyone on the network path can read it. Prefer https://.`, src: c.src });
  }
  const ctrl = new AbortController();
  let timedOut = false;
  const tm = setTimeout(() => { timedOut = true; ctrl.abort(); }, SEND_TIMEOUT_MS);
  const onAbort = () => ctrl.abort();
  for (const sig of [c.signal, runSignal]) if (sig) sig.addEventListener('abort', onAbort);
  let res;
  try {
    // exactly what the script described: no auth, cookies or other headers are added
    res = await backend.send({ method, url: target.href, headers, body: body === null ? { kind: 'none' } : { kind: 'text', text: body }, followRedirects: false, cookies: false }, ctrl.signal);
  } catch (e) {
    res = { error: timedOut ? `no response within ${SEND_TIMEOUT_MS / 1000} s.` : ctrl.signal.aborted ? 'the request or the script was stopped.' : e.message };
  } finally {
    clearTimeout(tm);
    for (const sig of [c.signal, runSignal]) if (sig) sig.removeEventListener('abort', onAbort);
  }
  if (!res || res.error) return fail(String((res && res.error) || 'no response.'), 'error', 'failed');
  const ms = res.timeMs ?? Math.round(performance.now() - started);
  Object.assign(entry, { level: 'info', text: `${method} ${target.href} → ${res.status} ${res.reason || ''} · ${fmtMs(ms)}`.replace(/ +·/, ' ·') });
  const text = res.binary ? '' : String(res.body ?? '');
  return { response: { code: res.status, status: res.reason || '', headers: (res.headers || []).slice(0, 500), body: text.slice(0, 10 * 1024 * 1024), responseTime: ms, size: res.size } };
}

/**
 * Names of every variable that can influence a request URL: placeholders in the URLs of all saved
 * requests (every collection) and all open tabs, expanded through variable values that themselves
 * contain placeholders ({{baseUrl}} = "{{scheme}}://{{host}}"), across every environment, every
 * collection's variables and globals. Shadowing doesn't matter: a value that is overridden today
 * takes effect the moment you switch environment. `complete` is false if a collection couldn't be read.
 */
export async function urlVariableNames(extraPairs = []) {
  let complete = true;
  const urls = []; // { label, url, colId }
  const hostHeaders = []; // Host header values also decide where a request lands on shared servers
  const headerOnly = []; // the header/auth part of hostHeaders (path-variable values are URL-encoded into the path)
  // A variable used in any header name or value (or API-key auth) could later become "Host: attacker", so all are guarded.
  const headerParts = (headers) => (Array.isArray(headers) ? headers : []).filter((x) => x && typeof x === 'object').flatMap((x) => [String(x.key ?? ''), String(x.value ?? '')]);
  const authParts = (auth) => { const a = authIn(auth); return a.type === 'apikey' ? [a.key, a.value] : []; };
  for (const c of state.colList) {
    try {
      const col = await withCol(c.id);
      eachRequest(col.item, (it) => {
        const rq = it.request && typeof it.request === 'object' ? it.request : {};
        urls.push({ label: `${c.name} / ${String(it.name ?? '') || 'Untitled'}`, url: urlIn(rq.url).raw, colId: c.id });
        hostHeaders.push(...urlIn(rq.url).pathVars.map((v) => v.value)); // path-variable values can rewrite the URL too
        hostHeaders.push(...headerParts(rq.header), ...authParts(rq.auth));
        headerOnly.push(...headerParts(rq.header), ...authParts(rq.auth));
      }, [], (parents) => parents.forEach((f) => { hostHeaders.push(...authParts(f.auth)); headerOnly.push(...authParts(f.auth)); }));
      hostHeaders.push(...authParts(col.auth));
      headerOnly.push(...authParts(col.auth));
    } catch (e) {
      if (!/Not a Postman v2 collection/.test(e.message)) complete = false; // a stray non-collection .json isn't a gap
    }
  }
  for (const t of state.tabs) {
    urls.push({ label: `${t.ed.name} (open tab)`, url: t.ed.url, colId: t.cid });
    hostHeaders.push(...(t.ed.pathVars || []).map((v) => v.value));
    hostHeaders.push(...t.ed.headers.flatMap((x) => [x.key, x.value]), ...authParts(authOut(t.ed.auth)));
    headerOnly.push(...t.ed.headers.flatMap((x) => [x.key, x.value]), ...authParts(authOut(t.ed.auth)));
  }
  const names = new Set();
  const add = (s) => { for (const m of String(s ?? '').matchAll(VAR_RE)) names.add(m[1]); };
  urls.forEach((u) => add(u.url));
  hostHeaders.forEach(add);
  // A computed name like {{base_{{stage}}}} can't be resolved statically: then every change counts as risky.
  const nested = /{{[^{}]*{{/;
  if ([...urls.map((u) => u.url), ...hostHeaders].some((x) => nested.test(String(x)))) complete = false;
  const pairs = [
    ...Object.values(state.envs).flatMap((d) => (d && d.values) || []),
    ...Object.values(state.cols).flatMap((c) => (c && c.variable) || []),
    ...extraPairs, // values a script just wrote: they may reference further variables
  ];
  const expand = (set, addTo) => {
    for (let grew = true; grew;) {
      const n = set.size;
      for (const p of pairs) if (p && set.has(p.key)) addTo(p.value);
      grew = set.size > n;
    }
  };
  expand(names, add);
  const headerNames = new Set();
  const addH = (x) => { for (const m of String(x ?? '').matchAll(VAR_RE)) headerNames.add(m[1]); };
  headerOnly.forEach(addH);
  expand(headerNames, addH);
  return { names, complete, urls, headerNames };
}

/**
 * Could variable k send any known request to a different server? It's replaced by a hostile value in every URL,
 * under the run's current values and under every environment: a variable that only ever lands in a path or query
 * (/orders/{{id}}) can't move the origin whatever its value, one in the scheme, host or port always does.
 */
const ORIGIN_CANARY = 'x@evil.invalid:1/#?';
export function canMoveOrigin(k, urls, runScopes, cid) {
  const envs = [null, ...Object.entries(state.envs).filter(([id]) => id !== GLOBALS_ID).map(([, d]) => d)];
  for (const u of urls) {
    const col = u.colId === cid ? runScopes.collection : colObj(state.cols[u.colId]);
    const variants = [merged({ ...runScopes, collection: col, local: {} }),
      ...envs.map((d) => merged({ globals: runScopes.globals, collection: col, environment: d ? envObj(d) : {}, local: {} }))];
    for (const vars of variants) {
      if (originOf(resolve(u.url, vars)) !== originOf(resolve(u.url, { ...vars, [k]: ORIGIN_CANARY }))) return true;
    }
  }
  return false;
}

/**
 * Scripts can't make network calls, but they can change (or delete) variables, and variables decide
 * where requests go. Any script change to a variable that can influence a request URL (see above)
 * needs the user's approval; in the runner (no one to ask) all of the script's variable changes are
 * dropped. So the saved variables only ever hold destinations the user approved, which makes them a
 * trusted baseline for the per-request check in execute().
 */
async function guardVarChanges(cid, ed, before, after, ask, logs) {
  const changed = [];
  for (const scope of ['environment', 'collection', 'globals']) {
    const b = before[scope], a = after[scope];
    for (const k of new Set([...Object.keys(b), ...Object.keys(a)])) {
      if (b[k] === a[k]) continue;
      changed.push({ scope, k, removed: !(k in a), value: a[k] });
      logs.push({ level: 'info', text: `Script ${k in a ? 'set' : 'removed'} ${scope} variable "${k}"`, src: 'ApiMan' });
    }
  }
  if (!changed.length) return after;

  const written = ['environment', 'collection', 'globals'].flatMap((sc) => Object.entries(after[sc]).map(([key, value]) => ({ key, value })));
  const { names, complete, urls } = await urlVariableNames(written);
  const risky = changed.filter((c) => names.has(c.k));
  if (!risky.length && complete) return after;

  // The prompt shows FULL values (never truncated: "...", or a long prefix, could hide the real host)
  // and the resulting destination of each affected request with the current environment.
  const varsFor = (sc, colId) => merged({ globals: sc.globals, environment: sc.environment, local: {},
    collection: colId === cid ? sc.collection : colObj(state.cols[colId]) });
  const moves = [];
  for (const u of urls) {
    const from = originOf(resolve(u.url, varsFor(before, u.colId)));
    const to = originOf(resolve(u.url, varsFor(after, u.colId)));
    if (from !== to) moves.push(`  ${u.label}:\n    ${from || '(unresolved)'}  →  ${to || '(unresolved)'}`);
  }
  const list = risky.map((c) => `  ${c.scope}.${c.k} ${c.removed ? '(removed)' : `= ${c.value}`}`).join('\n')
    || '  (some collections could not be read, so ApiMan cannot check them)';
  const where = moves.length
    ? `\n\nWith the current environment, requests would now go to:\n${moves.slice(0, 8).join('\n')}${moves.length > 8 ? `\n  …and ${moves.length - 8} more` : ''}`
    : '\n\nNo request changes destination with the current environment, but these variables are used in request URLs and would apply when you switch environments.';
  const ok = ask ? await ask(`A script changed variables that decide where requests are sent:\n\n${list}${where}\n\nSave the changes? Only allow this if you trust the scripts in this collection.`) : false;
  if (ok) return after;
  logs.push({ level: 'warn', text: `Not saved: the script changed variables used in request URLs (${risky.map((c) => `${c.scope}.${c.k}`).join(', ') || 'unverifiable'})${ask ? '' : '. Send the request on its own to approve them'}.`, src: 'ApiMan' });
  return JSON.parse(JSON.stringify(before));
}

/**
 * Runs the whole pipeline for an editor model. Used by Send (ask = confirm dialog) and by the
 * collection runner (ask = null: anything that needs approval is blocked).
 */
export async function execute({ ed, cid, itemId, iteration = 0, iterationCount = 1, iterationData = null, inRun = false, signal, persist = true, ask = null, runScopes = null, envId = state.activeEnv }) {
  // envId: the environment active when the request started (variable changes go there), or the one a Diff compares with
  // iterationData: this iteration's row of the Runner's data file, or Automation's test-data row for this case
  // (the user chose it, so it counts as saved values); scripts read it as pm.iterationData
  const logs = [], tests = [], warnings = [];
  const dataVars = dataRowVars(iterationData);
  const before = runScopes ? JSON.parse(JSON.stringify(runScopes)) : scopesFor(cid, envId);
  delete before.data;
  let scopes = JSON.parse(JSON.stringify(before));
  scopes.local = {};
  scopes.data = dataVars;
  let req = requestSnapshot(ed);
  // The destination baseline always comes from the SAVED (user-approved) variables and the user's data file,
  // never from values scripts carried over in memory during a run.
  const trusted = merged({ ...scopesFor(cid, envId), data: dataVars });
  const plannedOrigin = originOf(resolve(ed.url, trusted));
  const preScripts = scriptChain(cid, itemId, ed, 'prerequest');
  const info = { requestName: ed.name, requestId: itemId || '', iteration, iterationCount, eventName: 'prerequest' };
  let next = null; // pm.execution.setNextRequest: the last call wins
  const noteNext = (out, src) => {
    if (!out.next) return;
    next = out.next;
    if (!inRun) logs.push({ level: 'info', text: `pm.execution.setNextRequest(${next.to === null ? 'null' : JSON.stringify(next.to)}) only applies in the Runner, so it was ignored.`, src });
  };
  const envName = envId && state.envs[envId] ? state.envs[envId].name : '';
  if (!itemId && !ed._approvalId) ed._approvalId = uid();
  // pm.sendRequest: allowed destinations come from the saved variables, like plannedOrigin
  let allowedP = null;
  const allowed = () => (allowedP ||= collectionOrigins(cid, trusted).then((set) => (plannedOrigin && set.add(plannedOrigin), set)));
  const runWithSend = async (code, ctx, src) => {
    const sent = [];
    const out = await runScript(code, ctx, {
      onSendRequest: (spec, opts) => scriptSendRequest(spec, opts, {
        scope: cid || `scratch:${itemId || ed._approvalId}`, allowed, ask, signal, log: (l) => sent.push(l), src: `pm.sendRequest (${src})`,
      }),
    });
    return { ...out, sent };
  };

  let skip = false;
  for (const s of preScripts) {
    const out = await runWithSend(s.code, { vars: scopes, request: req, response: null, info, envName, iterationData }, `pre-request ${s.src}`);
    scopes = out.vars;
    req = out.request;
    logs.push(...out.logs.map((l) => ({ ...l, src: `pre-request (${s.src})` })), ...out.sent);
    tests.push(...out.tests);
    noteNext(out, `pre-request (${s.src})`);
    if (out.error) {
      logs.push({ level: 'error', text: out.error, src: `pre-request (${s.src})` });
      return { error: `Pre-request script (${s.src}) failed: ${out.error.replace(/\.$/, '')}. The request was not sent.`, logs, tests, warnings };
    }
    if (out.skip) { skip = true; break; } // later pre-request scripts don't run either
  }
  if (signal && signal.aborted) return { error: 'Request cancelled.', logs, tests, warnings };
  if (skip) {
    logs.push({ level: 'info', text: 'Skipped: a pre-request script called pm.execution.skipRequest(), so the request was not sent.', src: 'ApiMan' });
    if (persist) {
      try {
        scopes = await guardVarChanges(cid, ed, before, scopes, ask, logs);
        await persistScopes(cid, before, scopes, logs, envId);
      } catch (e) { logs.push({ level: 'error', text: `Couldn't save variable changes: ${e.message}`, src: 'ApiMan' }); }
    }
    // in the Runner a skip is not a failure; a single Send shows it like a request that wasn't sent
    return { skipped: true, error: inRun ? '' : 'Skipped: a pre-request script called pm.execution.skipRequest(), so the request was not sent.', logs, tests, warnings, scopes, next: inRun ? next : null };
  }

  const vars = merged(scopes);
  let authInfo = effectiveAuth(ed, cid, itemId);
  if (authInfo.auth.type === 'oauth2') {
    // resolved with the saved variables (trusted), never script-set ones: a script can't send the client secret elsewhere
    try { authInfo = { ...authInfo, auth: { ...authInfo.auth, _token: await oauthToken(authInfo.auth, trusted, { interactive: !!ask, owner: cid || '' }) } }; }
    catch (e) { return { error: `OAuth 2.0: ${e.message}`, logs, tests, warnings }; }
  }
  const built = buildWire(ed, req, vars, authInfo);
  if (built.error) return { error: built.error, logs, tests, warnings };
  const wire = built.wire;

  // A pre-request script may not silently send this request (and its auth) to a different server.
  const finalOrigin = originOf(wire.url);
  const approvalKey = `${cid || 'scratch'}:${itemId || ed._approvalId} -> ${finalOrigin}`;
  const hostOf = (hs) => ((hs.filter(([k]) => k.toLowerCase() === 'host').pop() || [])[1] || '').trim().toLowerCase(); // the server sends the last one
  const plannedHost = hostOf(requestSnapshot(ed).headers.map(([k, v]) => [k, resolve(v, trusted)]));
  const finalHost = hostOf(wire.headers);
  const hostChanged = finalHost !== plannedHost; // shared servers route by Host
  if ((finalOrigin !== plannedOrigin || hostChanged) && !approvedOrigins.has(`${approvalKey} host=${finalHost}`)) {
    const msg = hostChanged && finalOrigin === plannedOrigin
      ? `A script set the Host header to "${finalHost}". Shared servers use it to decide which site receives the request, so this can send your auth headers to a different site.\n\nSend it anyway? Only allow this if you trust the scripts in this collection.`
      : `A script changed where this request goes:\n\n  from ${plannedOrigin || '(unresolved URL)'}\n  to   ${finalOrigin}${finalHost ? ` (Host: ${finalHost})` : ''}\n\nSend it there, including your auth headers? Only allow this if you trust the scripts in this collection.`;
    if (!(ask && await ask(msg))) {
      logs.push({ level: 'warn', text: `Blocked: a script redirected the request to ${finalOrigin}.`, src: 'ApiMan' });
      return { error: `Not sent: a pre-request script changed the destination to ${finalOrigin}${ask ? '' : '. Send this request on its own to approve it'}.`, logs, tests, warnings };
    }
    approvedOrigins.add(`${approvalKey} host=${finalHost}`);
  }

  const target = new URL(wire.url);
  const sendsSecret = wire.headers.some(([k]) => /^(authorization|cookie|x-api-key)$/i.test(k)) || authInfo.auth.type === 'apikey';
  if (target.protocol === 'http:' && !isLocalHost(target.hostname) && sendsSecret) {
    warnings.push('Credentials were sent over plain HTTP, so anyone on the network path can read them. Prefer https://.');
  }

  let res;
  try {
    res = await backend.send(wire, signal);
  } catch (e) {
    res = { error: backend.mode === 'local' && e.name === 'TypeError' ? `ApiMan's local server isn't reachable. Is "python3 server.py" still running? (${e.message})` : e.message };
  }
  if (signal && signal.aborted) return { error: 'Request cancelled.', logs, tests, warnings, wire };
  if (res.redirectStripped && res.redirectStripped.length) {
    warnings.push(`Redirected to another site, so these headers were removed to protect your credentials: ${res.redirectStripped.join(', ')}.`);
  }
  for (const n of res.notes || []) warnings.push(n);
  if (res.clientCert) logs.push({ level: 'info', text: `Sent the client certificate set for ${res.clientCert} (Settings → Network).`, src: 'ApiMan' });
  if (res.redirectLimitHit) warnings.push(`Stopped after ${res.redirectLimit} redirects: the server kept redirecting. This is its last answer; raise the limit in Settings → Requests if the chain is expected.`);
  if (res.decodeNote) warnings.push(res.decodeNote);
  if (res.redirectBodyRefused) warnings.push(`Not followed: the server redirected (${res.status}) to another site, ${res.redirectBodyRefused}, which would have received this request's body. Send it there yourself if you trust it.`);

  if (!res.error) {
    info.eventName = 'test';
    const response = { code: res.status, status: res.reason || '', headers: res.headers || [], body: res.body ?? '', responseTime: res.timeMs, size: res.size };
    // pm.cookies: the jar's cookies for this URL (local), or what the response set (browser mode)
    const cookies = res.cookies || parseCookies(res.headers || []).map((c) => ({ name: c.name, value: c.value, domain: c.domain || '', path: c.path || '' }));
    // Test scripts see the request that went out (variables and path variables resolved), like Postman,
    // but not the auth ApiMan added to it.
    const sentReq = { method: wire.method, url: built.shown.url, headers: built.shown.headers, body: wire.body.kind === 'text' ? wire.body.text : req.body };
    for (const s of scriptChain(cid, itemId, ed, 'test')) {
      const out = await runWithSend(s.code, { vars: scopes, request: sentReq, response, info, envName, iterationData, cookies }, `tests ${s.src}`);
      scopes = out.vars;
      logs.push(...out.logs.map((l) => ({ ...l, src: `tests (${s.src})` })), ...out.sent);
      noteNext(out, `tests (${s.src})`);
      tests.push(...out.tests);
      if (out.error) {
        logs.push({ level: 'error', text: out.error, src: `tests (${s.src})` });
        tests.push({ name: `Test script (${s.src}) crashed`, passed: false, error: out.error });
      }
    }
  }
  if (persist) {
    try {
      scopes = await guardVarChanges(cid, ed, before, scopes, ask, logs);
      await persistScopes(cid, before, scopes, logs, envId);
    } catch (e) { logs.push({ level: 'error', text: `Couldn't save variable changes: ${e.message}`, src: 'ApiMan' }); }
  }
  return { res, wire, tests, logs, warnings, error: res.error || '', scopes, next: inRun ? next : null };
}
