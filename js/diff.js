// Comparing two responses: JSON and line diffs, ignored fields.
// Pure: no DOM, and it imports only pure modules (tests/js loads it in Node).
import { escapeHtml } from './util.js';

// ---------- response diff ----------
// Compare the latest response with the previous one, a pinned one, or the same request sent with another
// environment (staging vs prod). JSON is compared by field, so key order and formatting never show up as changes.
const VOLATILE_HEADERS = /^(date|age|expires|last-modified|etag|via|server-timing|set-cookie|content-length|report-to|nel|traceparent|tracestate|cf-ray|x-request-id|x-correlation-id|x-trace-id|x-amzn-requestid|x-amzn-trace-id|x-amz-cf-id|x-amz-cf-pop|x-amz-request-id|x-runtime|x-response-time|x-cache|x-cache-hits|x-served-by|x-timer|x-github-request-id|(x-)?ratelimit-(remaining|reset|used))$/i;
const DIFF_LIMIT = 2_000_000; // characters per body

/** Field-level JSON diff. Arrays of objects with a unique id/_id/uuid/key are matched by it, others by position. */
function diffJson(a, b, ignore = () => false, limit = 1000) {
  const changes = [];
  let ignored = 0, truncated = false;
  const kindOf = (v) => (v === null ? 'null' : Array.isArray(v) ? 'array' : typeof v);
  const same = (x, y) => JSON.stringify(x) === JSON.stringify(y);
  const step = (path, k) => (typeof k === 'number' ? `${path}[${k}]` : /^[A-Za-z_$][\w$-]*$/.test(k) ? (path ? `${path}.${k}` : k) : `${path}[${JSON.stringify(k)}]`);
  const idKey = (x, y) => {
    const objs = (arr) => arr.length && arr.every((o) => o && typeof o === 'object' && !Array.isArray(o));
    if (!objs(x) || !objs(y)) return null;
    for (const k of ['id', '_id', 'uuid', 'key']) {
      const ok = (arr) => arr.every((o) => typeof o[k] === 'string' || typeof o[k] === 'number') && new Set(arr.map((o) => o[k])).size === arr.length;
      if (ok(x) && ok(y)) return k;
    }
    return null;
  };
  const add = (c) => { if (changes.length >= limit) truncated = true; else changes.push(c); };
  const walk = (x, y, path, key) => {
    if (truncated) return;
    if (path && ignore(path, key)) { if (!same(x, y)) ignored++; return; }
    const kx = kindOf(x), ky = kindOf(y);
    if (kx !== ky) { add({ type: 'changed', path, before: x, after: y }); return; }
    if (kx === 'object') {
      for (const k of Object.keys(x)) {
        const p = step(path, k);
        if (!Object.hasOwn(y, k)) { if (ignore(p, k)) ignored++; else add({ type: 'removed', path: p, before: x[k] }); } else walk(x[k], y[k], p, k);
      }
      for (const k of Object.keys(y)) if (!Object.hasOwn(x, k)) { const p = step(path, k); if (ignore(p, k)) ignored++; else add({ type: 'added', path: p, after: y[k] }); }
      return;
    }
    if (kx === 'array') {
      const id = idKey(x, y);
      if (id) {
        const at = (o) => `${path}[${id}=${JSON.stringify(o[id])}]`;
        const inY = new Map(y.map((o) => [o[id], o]));
        const inX = new Set(x.map((o) => o[id]));
        const n0 = changes.length;
        for (const o of x) { if (inY.has(o[id])) walk(o, inY.get(o[id]), at(o), null); else add({ type: 'removed', path: at(o), before: o }); }
        for (const o of y) if (!inX.has(o[id])) add({ type: 'added', path: at(o), after: o });
        if (changes.length === n0 && x.map((o) => o[id]).join('\u0000') !== y.map((o) => o[id]).join('\u0000')) add({ type: 'changed', path: path || '(root)', note: 'same items, different order' });
        return;
      }
      for (let i = 0; i < Math.max(x.length, y.length); i++) {
        if (i >= y.length) add({ type: 'removed', path: step(path, i), before: x[i] });
        else if (i >= x.length) add({ type: 'added', path: step(path, i), after: y[i] });
        else walk(x[i], y[i], step(path, i), null);
      }
      return;
    }
    if (x !== y) add({ type: 'changed', path, before: x, after: y });
  };
  walk(a, b, '', null);
  return { changes, ignored, truncated };
}

/**
 * "Ignore" list: a bare name (updatedAt) ignores that field anywhere; a path (data.items[*].etag, meta.*) ignores
 * that path and everything under it. * matches within one segment, [*] any index or id.
 */
function diffIgnoreMatcher(spec) {
  const tokens = String(spec || '').split(/[,\n]/).map((s) => s.trim()).filter(Boolean);
  const names = new Set(tokens.filter((t) => /^[\w$-]+$/.test(t)));
  const res = tokens.filter((t) => !names.has(t)).map((t) => new RegExp('^' + t.replace(/^\$\.?/, '').split('*')
    .map((s) => s.replace(/[.+?^${}()|[\]\\]/g, '\\$&')).join('[^.\\[\\]]*') + '(?=$|[.[])'));
  return (path, key) => (key != null && names.has(String(key))) || res.some((re) => re.test(path));
}

/** Line diff (LCS after trimming the common start and end). Very large middles fall back to remove-all/add-all. */
function lineDiff(a, b) {
  const A = a.split('\n'), B = b.split('\n');
  let s = 0;
  while (s < A.length && s < B.length && A[s] === B[s]) s++;
  let e = 0;
  while (e < A.length - s && e < B.length - s && A[A.length - 1 - e] === B[B.length - 1 - e]) e++;
  const a2 = A.slice(s, A.length - e), b2 = B.slice(s, B.length - e);
  const ops = A.slice(0, s).map((l) => [' ', l]);
  const n = a2.length, m = b2.length;
  let coarse = false;
  if ((n + 1) * (m + 1) > 4_000_000) {
    coarse = true;
    a2.forEach((l) => ops.push(['-', l]));
    b2.forEach((l) => ops.push(['+', l]));
  } else {
    const w = m + 1, dp = new Uint32Array((n + 1) * w);
    for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) dp[i * w + j] = a2[i] === b2[j] ? dp[(i + 1) * w + j + 1] + 1 : Math.max(dp[(i + 1) * w + j], dp[i * w + j + 1]);
    let i = 0, j = 0;
    while (i < n && j < m) {
      if (a2[i] === b2[j]) { ops.push([' ', a2[i]]); i++; j++; } else if (dp[(i + 1) * w + j] >= dp[i * w + j + 1]) ops.push(['-', a2[i++]]); else ops.push(['+', b2[j++]]);
    }
    while (i < n) ops.push(['-', a2[i++]]);
    while (j < m) ops.push(['+', b2[j++]]);
  }
  A.slice(A.length - e).forEach((l) => ops.push([' ', l]));
  return { ops, coarse };
}

/** A copy without the ignored fields (same paths as diffJson), so the Lines view hides them too. */
function pruneIgnored(v, ignore, path = '', key = null) {
  const step = (k) => (typeof k === 'number' ? `${path}[${k}]` : /^[A-Za-z_$][\w$-]*$/.test(k) ? (path ? `${path}.${k}` : k) : `${path}[${JSON.stringify(k)}]`);
  if (Array.isArray(v)) {
    const id = ['id', '_id', 'uuid', 'key'].find((k) => v.length && v.every((o) => o && typeof o === 'object' && (typeof o[k] === 'string' || typeof o[k] === 'number')));
    return v.map((x, i) => pruneIgnored(x, ignore, id ? `${path}[${id}=${JSON.stringify(x[id])}]` : step(i), null));
  }
  if (v && typeof v === 'object') {
    const o = {};
    for (const k of Object.keys(v)) { const p = step(k); if (!ignore(p, k)) o[k] = pruneIgnored(v[k], ignore, p, k); }
    return o;
  }
  return v;
}
const sortKeysDeep = (v) => (Array.isArray(v) ? v.map(sortKeysDeep) : v && typeof v === 'object' ? Object.fromEntries(Object.keys(v).sort().map((k) => [k, sortKeysDeep(v[k])])) : v);
const parseJsonOrNull = (text) => { try { return { v: JSON.parse(text) }; } catch { return null; } };

/** Everything the Diff tab shows, computed from two outs. */
export function compareOuts(before, after, ignoreSpec) {
  const rb = before.res, ra = after.res;
  const ignore = diffIgnoreMatcher(ignoreSpec);
  const r = { status: [rb.status, ra.status], time: [rb.timeMs, ra.timeMs], size: [rb.size, ra.size], headers: [], hiddenHeaders: 0 };
  const hmap = (res) => { const m = new Map(); for (const [k, v] of res.headers || []) { const key = String(k).toLowerCase(); m.set(key, m.has(key) ? `${m.get(key)}, ${v}` : String(v)); } return m; };
  const hb = hmap(rb), ha = hmap(ra);
  for (const k of new Set([...hb.keys(), ...ha.keys()])) {
    if (hb.get(k) === ha.get(k)) continue;
    if (VOLATILE_HEADERS.test(k) || ignore(k, k)) { r.hiddenHeaders++; continue; }
    r.headers.push({ name: k, type: !hb.has(k) ? 'added' : !ha.has(k) ? 'removed' : 'changed', before: hb.get(k), after: ha.get(k) });
  }
  if (rb.binary || ra.binary) { r.body = { kind: 'binary', same: rb.bodyBase64 === ra.bodyBase64 && rb.size === ra.size }; return r; }
  const tb = rb.body ?? '', ta = ra.body ?? '';
  if (tb.length > DIFF_LIMIT || ta.length > DIFF_LIMIT) { r.body = { kind: 'large', same: tb === ta }; return r; }
  const jb = tb.trim() ? parseJsonOrNull(tb) : null, ja = ta.trim() ? parseJsonOrNull(ta) : null;
  if (jb && ja) {
    const d = diffJson(jb.v, ja.v, ignore);
    const canon = (v) => JSON.stringify(sortKeysDeep(pruneIgnored(v, ignore)), null, 2);
    r.body = { kind: 'json', ...d, lines: () => lineDiff(canon(jb.v), canon(ja.v)) };
  } else {
    const d = lineDiff(tb, ta);
    r.body = { kind: 'text', lines: () => d, count: d.ops.filter((o) => o[0] !== ' ').length };
  }
  return r;
}
export const diffCount = (r) => (r.status[0] !== r.status[1] ? 1 : 0) + r.headers.length
  + (r.body.kind === 'json' ? r.body.changes.length : r.body.kind === 'text' ? r.body.count : r.body.same ? 0 : 1);
function highlightJson(json) {
  return escapeHtml(json).replace(/(&quot;(?:\\.|(?!&quot;)[^\\])*?&quot;)(\s*:)?|\b(true|false|null)\b|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/g, (m, str, colon, lit) => {
    if (str) return colon ? `<span class="j-key">${str}</span>${colon}` : `<span class="j-str">${str}</span>`;
    if (lit) return `<span class="j-lit">${m}</span>`;
    return `<span class="j-num">${m}</span>`;
  });
}
