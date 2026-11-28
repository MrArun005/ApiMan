// Building the request that goes on the wire from the editor model, with variables applied.
// Pure: no DOM, and it imports only pure modules (tests/js loads it in Node).
import { utf8b64 } from './util.js';
import { applyPathVars } from './model.js';
import { missingVarMessage, resolve, unresolved } from './vars.js';

const CT_BY_LANG = { json: 'application/json', text: 'text/plain', xml: 'application/xml', html: 'text/html', javascript: 'application/javascript' };

/** Builds the exact request to send. Returns { wire } or { error }. */
export function buildWire(ed, req, vars, authInfo) {
  const r = (s) => resolve(s, vars);
  let url = r(applyPathVars(req.url, ed.pathVars, r)).trim();
  if (url && !/^[a-z][\w+.-]*:\/\//i.test(url)) url = 'http://' + url;
  const headers = req.headers.map(([k, v]) => [r(k).trim(), r(v)]).filter(([k]) => k)
    // only one Host header may exist (the last wins, as on the wire), so checks and sending agree
    .filter(([k], i, all) => k.toLowerCase() !== 'host' || all.slice(i + 1).every(([k2]) => k2.trim().toLowerCase() !== 'host'));
  const has = (n) => headers.some(([k]) => k.toLowerCase() === n);
  const checks = [url, ...headers.flat()];
  const shown = { url, headers: headers.map((p) => [...p]) }; // what test scripts see: resolved, without auth
  const auth = authInfo.auth;

  if (auth.type === 'bearer' && auth.token && !has('authorization')) { headers.push(['Authorization', 'Bearer ' + r(auth.token)]); checks.push(auth.token); }
  if (auth.type === 'basic' && (auth.username || auth.password) && !has('authorization')) {
    headers.push(['Authorization', 'Basic ' + utf8b64(`${r(auth.username)}:${r(auth.password)}`)]);
    checks.push(auth.username, auth.password);
  }
  if (auth.type === 'oauth2' && auth._token && !has('authorization')) {
    const prefix = String(auth.headerPrefix ?? 'Bearer').trim();
    headers.push(['Authorization', (prefix ? prefix + ' ' : '') + auth._token.accessToken]);
  }
  if (auth.type === 'apikey' && auth.key) {
    if (auth.in === 'query') {
      try { const u = new URL(url); u.searchParams.append(r(auth.key), r(auth.value)); url = u.toString(); } catch { /* reported below */ }
    } else if (!has(r(auth.key).toLowerCase())) headers.push([r(auth.key), r(auth.value)]);
    checks.push(auth.key, auth.value);
  }

  const b = ed.body;
  let body = { kind: 'none' };
  const setCT = (ct) => { if (!has('content-type')) { headers.push(['Content-Type', ct]); shown.headers.push(['Content-Type', ct]); } };
  if (b.mode === 'raw') {
    body = { kind: 'text', text: r(b.raw) };
    checks.push(b.raw);
    setCT(CT_BY_LANG[b.lang] || 'text/plain');
  } else if (b.mode === 'urlencoded') {
    const rows = b.urlencoded.filter((x) => !x.disabled && x.key);
    body = { kind: 'text', text: new URLSearchParams(rows.map((x) => [r(x.key), r(x.value)])).toString() };
    checks.push(...rows.flatMap((x) => [x.key, x.value]));
    setCT('application/x-www-form-urlencoded');
  } else if (b.mode === 'formdata') {
    const rows = b.formdata.filter((x) => !x.disabled && x.key);
    const missing = rows.filter((x) => x.type === 'file' && !x.file);
    if (missing.length) return { error: `Choose a file for form field "${missing[0].key}" (files aren't stored in collections, so pick it again after reloading).` };
    body = { kind: 'formdata', fields: rows.map((x) => (x.type === 'file' ? { key: r(x.key), file: x.file } : { key: r(x.key), value: r(x.value) })) };
    checks.push(...rows.filter((x) => x.type !== 'file').flatMap((x) => [x.key, x.value]));
  } else if (b.mode === 'file') {
    if (!b.fileObj) return { error: 'Choose a file to send as the binary body.' };
    body = { kind: 'file', file: b.fileObj };
    setCT(b.fileObj.type || 'application/octet-stream');
  } else if (b.mode === 'graphql') {
    let variables = {};
    const vtext = r(b.gqlVars).trim();
    if (vtext) { try { variables = JSON.parse(vtext); } catch (e) { return { error: `GraphQL variables aren't valid JSON: ${e.message}` }; } }
    body = { kind: 'text', text: JSON.stringify({ query: r(b.gqlQuery), variables }) };
    checks.push(b.gqlQuery);
    setCT('application/json');
  }

  if (!url) return { error: 'Enter a URL.' };
  if (!/^[A-Z]{1,16}$/.test(req.method)) return { error: `"${req.method}" isn't a valid HTTP method.` };
  const missingVars = unresolved(checks.map(r));
  if (missingVars.length) return { error: missingVarMessage(missingVars, vars) };
  try { new URL(url); } catch { return { error: `"${url}" isn't a valid URL.` }; }
  return { wire: { method: req.method, url, headers, body }, shown };
}

export function requestSnapshot(ed) {
  return {
    method: ed.method,
    url: ed.url,
    headers: ed.headers.filter((x) => !x.disabled && x.key).map((x) => [x.key, x.value]),
    body: ed.body.mode === 'raw' ? ed.body.raw : null,
  };
}

/**
 * Runs the whole pipeline for an editor model. Used by Send and by the collection runner.
 * Returns { res, wire, tests, logs, warnings, error }.
 */
export function originOf(url) {
  const u = String(url || '').trim();
  try { return new URL(/^[a-z][\w+.-]*:\/\//i.test(u) ? u : `http://${u}`).origin; } catch { return null; }
}
