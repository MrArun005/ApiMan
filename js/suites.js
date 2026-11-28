// API suites: matching a collection to a Robot project, test data into cases.
// Pure: no DOM, and it imports only pure modules (tests/js loads it in Node).
import { eachRequest, fromItem } from './model.js';

// =====================================================================================================
// API suites: a Postman collection paired with a Robot Framework project (same APIs), run with its test data
// =====================================================================================================
export const slugOf = (s) => String(s ?? '').toLowerCase().replace(/[^a-z0-9]+/g, '');
export const normKey = (k) => String(k ?? '').replace(/[\s_]/g, '').toLowerCase(); // how Robot matches variable names
/** A path segment that stands for a value: {{id}}, ${ID}, :id, {id}, <id>, 42, a UUID or an object id. */
const isWildSeg = (seg) => !seg || /\{\{|\$\{|^:|^\{.*\}$|^<.*>$/.test(seg) || /^\d+$/.test(seg) || /^[0-9a-f]{8}-[0-9a-f]{4}-/i.test(seg) || /^[0-9a-f]{24}$/i.test(seg);
/** The path of a request URL, whatever its host looks like: {{baseUrl}}/x, ${BASE_URL}/x, https://h/x, {{host}}:{{port}}/x. */
function urlPath(raw) {
  let u = String(raw ?? '').trim().split('#')[0].split('?')[0];
  u = u.replace(/^(\{\{[^{}]+\}\}|\$\{[^{}]+\})/, '');
  if (/^:\/\//.test(u)) u = u.replace(/^:\/\/[^/]*/, '');           // {{protocol}}://{{host}}/x
  const m = u.match(/^[a-z][a-z0-9+.-]*:\/\/[^/]*(.*)$/i);
  if (m) u = m[1];
  else if (!u.startsWith('/')) { const i = u.indexOf('/'); u = i < 0 ? '' : u.slice(i); } // host/x, :{{port}}/x
  return u.replace(/\/{2,}/g, '/') || '/';
}
const pathSig = (method, url) => ({ method: String(method || 'GET').toUpperCase(), segs: urlPath(url).split('/').filter(Boolean).map((x) => x.toLowerCase()) });
/** Same endpoint: same method, same number of segments, every fixed segment equal, and at least one fixed segment
 *  in common (so /{{x}} doesn't match every one-segment path, and a bare "/" is no evidence of the same API). */
function sigMatch(a, b) {
  if (a.method !== b.method || a.segs.length !== b.segs.length) return false;
  let fixed = 0;
  for (let i = 0; i < a.segs.length; i++) {
    if (isWildSeg(a.segs[i]) || isWildSeg(b.segs[i])) continue;
    if (a.segs[i] !== b.segs[i]) return false;
    fixed++;
  }
  return fixed > 0;
}
/** Which of a collection's requests the Robot project also calls: { covered: Set(item ids), total }. */
export function coverage(endpoints, col) {
  const eps = (endpoints || []).map((e) => pathSig(e.method, e.path));
  const covered = new Set();
  let total = 0;
  eachRequest(col.item || [], (item) => {
    total++;
    const ed = fromItem(item);
    if (!String(ed.url).trim()) return; // a request with no URL calls nothing
    const sig = pathSig(ed.method, ed.url);
    if (eps.some((e) => sigMatch(sig, e))) covered.add(item.id);
  });
  return { covered, total };
}

/** CSV/TSV text as rows (objects by header): quotes, "" escapes, newlines in quotes, BOM, ; or tab or | separators. */
function parseDelimited(text) {
  text = String(text).replace(/^﻿/, '');
  const firstLine = text.split(/\r?\n/, 1)[0];
  const delim = [',', ';', '\t', '|'].map((d) => [d, firstLine.split(d).length]).sort((a, b) => b[1] - a[1])[0][0];
  const rows = [];
  let row = [], field = '', quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"') { if (text[i + 1] === '"') { field += '"'; i++; } else quoted = false; } else field += c;
    } else if (c === '"' && field === '') quoted = true;
    else if (c === delim) { row.push(field); field = ''; }
    else if (c === '\n' || c === '\r') { if (c === '\r' && text[i + 1] === '\n') i++; row.push(field); field = ''; rows.push(row); row = []; }
    else field += c;
  }
  if (field !== '' || row.length) { row.push(field); rows.push(row); }
  const lines = rows.filter((r) => r.some((x) => x.trim() !== ''));
  if (lines.length < 2) return [];
  const head = lines[0].map((x) => x.trim());
  return lines.slice(1).map((r) => Object.fromEntries(head.map((h, i) => [h, String(r[i] ?? '').trim()]).filter(([h]) => h)));
}
const cellText = (v) => (v == null ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v));
/** The test data in one file: [{ name, source, rows }]. JSON: a list of rows, { "request name": [rows] }, or one row. */
export function datasetsFrom(path, text) {
  const base = path.split('/').pop().replace(/\.[^.]+$/, '');
  const rowsOf = (list) => list.filter((r) => r && typeof r === 'object' && !Array.isArray(r)).map((r) => Object.fromEntries(Object.entries(r).map(([k, v]) => [k, cellText(v)])));
  if (/\.(csv|tsv)$/i.test(path)) { const rows = parseDelimited(text); return rows.length ? [{ name: base, source: path, rows }] : []; }
  if (!/\.json$/i.test(path)) return [];
  let data;
  try { data = JSON.parse(text); } catch { return []; }
  if (Array.isArray(data)) { const rows = rowsOf(data); return rows.length ? [{ name: base, source: path, rows }] : []; }
  if (!data || typeof data !== 'object') return [];
  const lists = Object.entries(data).filter(([, v]) => Array.isArray(v) && v.some((r) => r && typeof r === 'object' && !Array.isArray(r)));
  if (lists.length) return lists.map(([k, v]) => ({ name: k, source: `${path} › ${k}`, rows: rowsOf(v) })).filter((d) => d.rows.length);
  if (Object.values(data).every((v) => v === null || typeof v !== 'object' || !Array.isArray(v))) return [{ name: base, source: path, rows: rowsOf([data]) }];
  return [];
}
export const EXPECT_COLS = new Set(['expectedstatus', 'expectstatus', 'expectedstatuscode', 'expectedcode']);
export const LABEL_COLS = new Set(['case', 'testcase', 'casename', 'scenario']);
export const SKIP_COLS = new Set(['skip']);
export const REQUEST_COLS = new Set(['request', 'requestname', 'endpoint', 'api']);
export const truthy = (v) => /^(true|yes|y|1|x)$/i.test(String(v).trim());
export const MAX_ROWS_PER_REQUEST = 100, MAX_CASES = 5000;

/** A data column's name as a field path: "items[0].Quantity" -> "items.0.quantity" (case, spaces, _ ignored per part). */
export const fieldKey = (k) => String(k).replace(/\[(\d+)\]/g, '.$1').split('.').map(normKey).filter(Boolean).join('.');
/** The fields a request already has that a data column of the same name can fill: [{ kind, key, path }]. */
export function requestFields(ed) {
  const out = [];
  const q = String(ed.url).split('#')[0];
  const qi = q.indexOf('?');
  if (qi >= 0) for (const pair of q.slice(qi + 1).split('&')) { const k = pair.split('=')[0]; if (k) { let key = k; try { key = decodeURIComponent(k); } catch { /* as written */ } out.push({ kind: 'query', key, match: fieldKey(key) }); } }
  for (const v of ed.pathVars || []) if (v.key) out.push({ kind: 'path', key: v.key, match: fieldKey(v.key) });
  const b = ed.body || {};
  if (b.mode === 'raw' && /^\s*[[{]/.test(b.raw || '')) {
    let json = null;
    try { json = JSON.parse(b.raw); } catch { /* {{x}} outside quotes: its fields can't be filled from data */ }
    const walk = (v, path, depth) => {
      if (depth > 5 || v === null || typeof v !== 'object') return;
      for (const [k, x] of Object.entries(v)) {
        const pth = [...path, k];
        out.push({ kind: 'body', path: pth, key: pth.join('.'), match: pth.map((y) => normKey(y)).join('.') });
        walk(x, pth, depth + 1);
      }
    };
    if (json) walk(json, [], 0);
  }
  if (b.mode === 'urlencoded' || b.mode === 'formdata') for (const f of (b[b.mode] || [])) if (f.key && f.type !== 'file' && !f.disabled) out.push({ kind: 'form', key: f.key, match: fieldKey(f.key) });
  return out;
}
/** A cell as the type the field had: 2 stays a number, true a boolean, {"a":1} an object. */
function typedCell(orig, cell) {
  const c = String(cell);
  if (typeof orig === 'number' && c.trim() !== '' && Number.isFinite(Number(c))) return Number(c);
  if (typeof orig === 'boolean' && /^(true|false)$/i.test(c.trim())) return /^true$/i.test(c.trim());
  if (orig !== null && typeof orig === 'object') { try { return JSON.parse(c); } catch { return c; } }
  if (orig === null && c.trim() === 'null') return null;
  return c;
}
/** Fill a request's own fields from one row of test data (in place); the host is never touched. */
export function applyBind(ed, bind) {
  if (!bind || !bind.length) return ed;
  let json = null;
  for (const b of bind) {
    if (b.kind === 'query') {
      const [base, ...hash] = String(ed.url).split('#');
      const qi = base.indexOf('?');
      if (qi < 0) continue;
      const parts = base.slice(qi + 1).split('&').map((pair) => {
        const [k] = pair.split('=');
        let key = k; try { key = decodeURIComponent(k); } catch { /* as written */ }
        return key === b.key ? `${k}=${encodeURIComponent(b.value)}` : pair;
      });
      ed.url = `${base.slice(0, qi)}?${parts.join('&')}${hash.length ? `#${hash.join('#')}` : ''}`;
    } else if (b.kind === 'path') {
      ed.pathVars = (ed.pathVars || []).map((v) => (v.key === b.key ? { ...v, value: b.value } : v));
    } else if (b.kind === 'form') {
      for (const f of ed.body[ed.body.mode] || []) if (f.key === b.key && f.type !== 'file') f.value = b.value;
    } else if (b.kind === 'body') {
      try { json = json ?? JSON.parse(ed.body.raw); } catch { continue; }
      let o = json;
      for (const k of b.path.slice(0, -1)) { if (o == null || typeof o !== 'object') break; o = o[k]; }
      const last = b.path[b.path.length - 1];
      if (o && typeof o === 'object' && Object.hasOwn(o, last)) o[last] = typedCell(o[last], b.value);
    }
  }
  if (json) ed.body.raw = JSON.stringify(json, null, 2);
  return ed;
}

/** Pass or fail for one case: an error fails; an expected status (from the data) must match; otherwise the request's
 *  own tests decide, and with no tests a 4xx/5xx fails. */
export function caseVerdict(out, testCase) {
  if (out.error) return { status: 'FAIL', message: out.error };
  const failed = out.tests.filter((x) => x.passed === false);
  if (testCase.expect != null) { // the row says what this case must answer (often a 4xx): that decides it, not the request's happy-path tests
    return out.res.status === testCase.expect ? { status: 'PASS', message: '' } : { status: 'FAIL', message: `Expected status ${testCase.expect}, got ${out.res.status}.` };
  }
  if (failed.length) return { status: 'FAIL', message: `${failed[0].name}: ${failed[0].error || 'failed'}${failed.length > 1 ? ` (+${failed.length - 1} more)` : ''}` };
  if (testCase.expect == null && !out.tests.length && out.res.status >= 400) return { status: 'FAIL', message: `HTTP ${out.res.status}${out.res.reason ? ` ${out.res.reason}` : ''}` };
  return { status: 'PASS', message: '' };
}
export const headerObj = (h) => Object.fromEntries((h || []).map((x) => (Array.isArray(x) ? x : [x.key, x.value])).filter(([k]) => k));
