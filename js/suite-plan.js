// API suites: planning a run of the selected collection with its test data.
import { scopesFor, state } from './state.js';
import { eachRequest, fromItem } from './model.js';
import { colObj, merged, resolve, unresolved } from './vars.js';
import { effectiveAuth } from './execute.js';
import { appKey } from './automation.js';
import {
  EXPECT_COLS, LABEL_COLS, MAX_CASES, MAX_ROWS_PER_REQUEST, REQUEST_COLS, SKIP_COLS, coverage, fieldKey, normKey,
  requestFields, slugOf, truthy
} from './suites.js';

/** The collection a project's tests call the most (null when none shares a request). A pair someone chose wins;
 *  a collection someone paired with another project isn't picked automatically. */
export function pairFor(project, pairs = {}) {
  if (Object.hasOwn(pairs, project.id)) {
    const cid = pairs[project.id];
    return cid && state.cols[cid] ? { cid, auto: false, ...coverage(project.endpoints, state.cols[cid]) } : null;
  }
  const taken = new Set(Object.entries(pairs).filter(([pid, cid]) => pid !== project.id && cid).map(([, cid]) => cid));
  let best = null;
  for (const c of state.colList) {
    const col = state.cols[c.id];
    if (!col || taken.has(c.id)) continue;
    const cov = coverage(project.endpoints, col);
    if (!cov.covered.size) continue;
    const words = (x) => new Set(String(x).toLowerCase().split(/[^a-z0-9]+/).filter((w) => w.length > 2));
    const pw = words(project.name);
    const named = [...words(c.name)].filter((w) => pw.has(w)).length; // a tie goes to the collection named like the project
    if (!best || cov.covered.size > best.covered.size || (cov.covered.size === best.covered.size && named > best.named)) best = { cid: c.id, auto: true, named, ...cov };
  }
  return best;
}

/** The {{variables}} a request needs that the environment and collection don't give, and the one that names its host. */
function requestNeeds(ed, cid, envId, itemId) {
  const auth = effectiveAuth(ed, cid, itemId).auth;
  const text = JSON.stringify({ url: ed.url, headers: (ed.headers || []).filter((x) => !x.disabled), pathVars: ed.pathVars, body: ed.body, auth });
  const have = merged(scopesFor(cid, envId));
  const hostVar = (String(ed.url).trim().match(/^\{\{\s*([^{}]+?)\s*\}\}/) || [])[1] || null;
  const need = unresolved([text]).filter((k) => !k.startsWith('$') && !Object.hasOwn(have, k) && k !== hostVar);
  return { need, hostVar, hostMissing: !!hostVar && !Object.hasOwn(have, hostVar) };
}

/** For every request: the test data rows it's sent with. In order: a file (or JSON key) named after the request or
 *  its folder; rows of a "request" column naming it; else the data whose columns fill most of what it needs. */
export function planSuite(cid, envId, datasets, endpoints) {
  const col = state.cols[cid];
  const cov = coverage(endpoints, col);
  const plan = [];
  let cases = 0, capped = false;
  eachRequest(col.item || [], (item, parents) => {
    const ed = fromItem(item);
    const { need, hostVar, hostMissing } = requestNeeds(ed, cid, envId, item.id);
    const names = [ed.name, ...parents.map((x) => x.name).reverse()].map(slugOf).filter(Boolean);
    let ds = null, rows = null, why = '';
    for (const n of names) { // nearest name first: the request, then its folders
      ds = datasets.find((d) => slugOf(d.name) === n);
      if (ds) { rows = ds.rows; why = 'named after it'; break; }
    }
    if (!ds) {
      for (const d of datasets) {
        const rc = Object.keys(d.rows[0] || {}).find((k) => REQUEST_COLS.has(normKey(k)));
        const mine = rc ? d.rows.filter((r) => slugOf(r[rc]) === slugOf(ed.name)) : [];
        if (mine.length) { ds = d; rows = mine; why = 'rows for it'; break; }
      }
    }
    if (!ds && need.length) {
      const wanted = new Set(need.map(normKey));
      const scored = datasets.map((d) => [d, Object.keys(d.rows[0] || {}).filter((k) => wanted.has(normKey(k))).length]).filter(([, n]) => n > 0)
        .sort((a, b) => b[1] - a[1] || slugOf(b[0].name).includes(slugOf(ed.name)) - slugOf(a[0].name).includes(slugOf(ed.name)));
      if (scored.length) { [ds] = scored[0]; rows = ds.rows; why = 'its columns fill what it needs'; }
    }
    if (!String(ed.url).trim()) { plan.push({ item, ed, folder: parents.map((x) => x.name).join(' / '), need: [], hostVar: null, hostMissing: false, source: '', why: '', covered: false, fills: [], missing: [], cases: [], truncated: 0, binds: [], unused: [], bodyNote: '', skipReason: 'it has no URL' }); return; }
    const item0 = { item, ed, folder: parents.map((x) => x.name).join(' / '), need, hostVar, hostMissing, source: ds ? ds.source : '', why, covered: cov.covered.has(item.id), fills: [], missing: [], cases: [], truncated: 0, binds: [], unused: [], bodyNote: '' };
    if (ds) {
      const usable = rows.filter((r) => !Object.entries(r).some(([k, v]) => SKIP_COLS.has(normKey(k)) && truthy(v)));
      item0.truncated = Math.max(0, usable.length - MAX_ROWS_PER_REQUEST);
      const cols = [...new Set((usable.length ? usable : rows).flatMap((r) => Object.keys(r)))]; // JSON rows may differ in keys
      const byNorm = new Map(cols.map((k) => [normKey(k), k]));
      item0.fills = need.filter((k) => byNorm.has(normKey(k)));
      item0.missing = need.filter((k) => !byNorm.has(normKey(k)));
      // the request's own fields of the same name (body, query, path, form): filled too, unless a {{variable}} took the column
      const special = (k) => [EXPECT_COLS, LABEL_COLS, SKIP_COLS, REQUEST_COLS].some((set) => set.has(normKey(k)));
      const varCols = new Set(item0.fills.map((k) => byNorm.get(normKey(k))));
      const fields = requestFields(ed);
      item0.binds = cols.filter((c) => !special(c) && !varCols.has(c)).map((c) => [c, fields.find((f) => f.match === fieldKey(c))]).filter(([, f]) => f);
      item0.unused = cols.filter((c) => !special(c) && !varCols.has(c) && !item0.binds.some(([b]) => b === c) && !(hostVar && normKey(c) === normKey(hostVar)));
      if (/^\s*[[{]/.test((ed.body && ed.body.raw) || '') && ed.body.mode === 'raw' && !fields.some((f) => f.kind === 'body')) item0.bodyNote = 'its body has a {{variable}} outside quotes, so body fields are not filled from data';
      usable.slice(0, MAX_ROWS_PER_REQUEST).forEach((r, i) => {
        const data = {};
        let expect = null, label = '';
        for (const [k, v] of Object.entries(r)) {
          const nk = normKey(k);
          if (EXPECT_COLS.has(nk)) { expect = /^\d{3}$/.test(v) ? Number(v) : null; continue; }
          if (LABEL_COLS.has(nk)) { label = v; continue; }
          if (SKIP_COLS.has(nk) || REQUEST_COLS.has(nk)) continue;
          if (hostVar && nk === normKey(hostVar)) continue; // test data never decides which server a request goes to
          data[k] = v;
        }
        for (const k of item0.fills) { const c = byNorm.get(normKey(k)); if (c !== k && r[c] !== undefined) data[k] = r[c]; } // employee_id fills {{employeeId}}
        const bind = item0.binds.filter(([c]) => r[c] !== undefined).map(([c, f]) => ({ kind: f.kind, key: f.key, path: f.path, value: r[c] })); // a row without that key leaves the field as it is
        item0.cases.push({ label: label || (usable.length > 1 ? `row ${i + 1}` : ''), data, expect, bind });
      });
      if (!item0.cases.length) item0.skipReason = 'every row of its test data is marked skip'; // never sent without its data
    } else {
      item0.missing = need;
      item0.cases.push({ label: '', data: null, expect: null });
    }
    if (cases + item0.cases.length > MAX_CASES) { capped = true; item0.cases = []; }
    cases += item0.cases.length;
    plan.push(item0);
  });
  return { col, plan, cases, capped, covered: cov.covered.size, total: cov.total };
}

/** The {{variables}} a collection's requests use that it doesn't define itself (what an environment must give). */
export function collectionVars(cid) {
  const col = state.cols[cid];
  if (!col) return [];
  const own = colObj(col);
  const out = new Set();
  eachRequest(col.item || [], (item) => {
    const ed = fromItem(item);
    const text = JSON.stringify({ url: ed.url, headers: ed.headers, pathVars: ed.pathVars, body: ed.body, auth: effectiveAuth(ed, cid, item.id).auth });
    for (const k of unresolved([text])) if (!k.startsWith('$') && !Object.hasOwn(own, k)) out.add(k);
  });
  return [...out];
}

/** The apps (scheme, host, port) a collection's requests go to by themselves: literal URLs, or its own variables. */
export function collectionHosts(cid) {
  const col = state.cols[cid];
  const out = new Set();
  if (!col) return out;
  const own = colObj(col);
  eachRequest(col.item || [], (item) => {
    const url = resolve(fromItem(item).url, own).trim();
    if (/^https?:\/\/[^/{}]+/i.test(url)) out.add(appKey(url));
  });
  return out;
}
