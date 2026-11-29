// Runner results and reports: masking secrets, HTML, JSON and JUnit reports.
// Pure: no DOM, and it imports only pure modules (tests/js loads it in Node).
import { REASONS, escapeHtml, fmtMs, fmtSize } from './util.js';

// ---------- runner: results and reports ----------
// Reports are built from data by our code: every value (names, URLs, messages, bodies) is escaped, and secret headers are masked.
const REPORT_BODY_MAX = 64 * 1024; // per body kept for "Include headers and bodies"
export const REPORT_BODIES_BUDGET = 40 * 1024 * 1024; // per run; later results keep no bodies
export const REPORT_MASK = '•••';
export const REPORT_SECRET_HEADER = /^(authorization|proxy-authorization|cookie|set-cookie)$|token|secret|password|passwd|api[-_]?key|session|signature|access[-_]?key|private[-_]?key|credential/i;
export const REPORT_SECRET_PARAM = /token|secret|password|passwd|api[-_]?key|^key$|signature|^sig$|session|^auth|access[-_]?key|private[-_]?key|credential/i;
const maskHeaders = (hs) => (Array.isArray(hs) ? hs : []).map(([k, v]) => [String(k), REPORT_SECRET_HEADER.test(String(k)) ? REPORT_MASK : String(v ?? '')]);
/** The URL with the password and secret-looking query values (token, api_key, …) replaced. */
function maskUrl(u) {
  const s = String(u ?? '');
  let x;
  try { x = new URL(s); } catch { return s; }
  let changed = false;
  if (x.password) { x.password = 'x'; changed = true; }
  const parts = x.search.slice(1).split('&').filter(Boolean).map((p) => {
    const [k, ...v] = p.split('=');
    let name = k;
    try { name = decodeURIComponent(k.replace(/\+/g, ' ')); } catch { /* keep the raw name */ }
    if (v.length && REPORT_SECRET_PARAM.test(name)) { changed = true; return `${k}=${REPORT_MASK}`; }
    return p;
  });
  if (!changed) return s;
  const auth = x.username ? `${x.username}${x.password ? `:${REPORT_MASK}` : ''}@` : '';
  return `${x.protocol}//${auth}${x.host}${x.pathname}${parts.length ? `?${parts.join('&')}` : ''}${x.hash}`;
}
function wireBodyText(wire) {
  const b = wire && wire.body;
  if (!b || b.kind === 'none') return '';
  if (b.kind === 'text') return String(b.text ?? '');
  if (b.kind === 'formdata') return (b.fields || []).map((f) => `${f.key}=${f.file ? `@${f.file.name || 'file'}` : f.value}`).join('\n');
  if (b.kind === 'file') return `(file ${b.file ? b.file.name : ''})`;
  return '';
}

/** One finished request of a run, as the reports and `server.py run` see it. budget: { left } bytes for bodies. */
export function runResultRecord({ it, dataRow, parents, ed, out }, budget = null) {
  const ok = !!(out.res && !out.error);
  let request = null, response = null;
  if (budget && budget.left > 0 && out.wire) {
    const cut = (t) => (t.length > REPORT_BODY_MAX ? `${t.slice(0, REPORT_BODY_MAX)}\n… (cut at ${fmtSize(REPORT_BODY_MAX)})` : t);
    request = { headers: out.wire.headers.map(([k, v]) => [String(k), String(v)]), body: cut(wireBodyText(out.wire)) };
    if (ok) response = { headers: (out.res.headers || []).map(([k, v]) => [String(k), String(v)]), body: out.res.binary ? `(binary, ${fmtSize(out.res.size || 0)})` : cut(String(out.res.body ?? '')) };
    budget.left -= (request.body.length + (response ? response.body.length : 0)) * 2 + 2048;
  }
  return {
    iteration: it + 1, dataRow: dataRow ?? null, name: ed.name, path: parents.map((p) => p.name),
    method: out.wire ? out.wire.method : ed.method, url: out.wire ? out.wire.url : ed.url,
    status: ok ? out.res.status : null, reason: ok ? (out.res.reason || REASONS[out.res.status] || '') : '',
    timeMs: ok ? out.res.timeMs : null, size: ok ? out.res.size : null, error: out.error || '', skipped: !!out.skipped,
    warnings: out.warnings || [], tests: out.tests.map((x) => ({ name: x.name, passed: x.passed, error: x.error || '' })),
    logs: (out.logs || []).filter((l) => l.level === 'error' || l.level === 'warn').map((l) => `${l.src ? `${l.src}: ` : ''}${l.text}`).slice(0, 20),
    request, response,
  };
}
/** What leaves the app (CLI events, JSON report): URL secrets masked; headers and bodies only with bodies, masked. */
export function publicResult(r, bodies = false) {
  const { request, response, ...rest } = r;
  const out = { ...rest, url: maskUrl(r.url) };
  if (bodies) {
    out.request = request ? { headers: maskHeaders(request.headers), body: request.body } : null;
    out.response = response ? { headers: maskHeaders(response.headers), body: response.body } : null;
  }
  return out;
}
function runStats(run) {
  const R = run.results;
  const tests = R.flatMap((r) => r.tests);
  const sent = R.filter((r) => !r.error && !r.skipped && r.status != null);
  const totalMs = sent.reduce((a, r) => a + (r.timeMs || 0), 0);
  const classes = { '2xx': 0, '3xx': 0, '4xx': 0, '5xx': 0, other: 0 };
  for (const r of sent) { const k = `${String(r.status)[0]}xx`; if (k in classes) classes[k]++; else classes.other++; }
  return {
    requests: R.length, sent: sent.length, errors: R.filter((r) => r.error).length, skipped: R.filter((r) => r.skipped).length,
    pass: tests.filter((t) => t.passed === true).length, fail: tests.filter((t) => t.passed === false).length, skippedTests: tests.filter((t) => t.passed === null).length,
    totalMs, avgMs: sent.length ? Math.round(totalMs / sent.length) : null, classes,
  };
}

/** One self-contained HTML file: no scripts, no external assets, a CSP that allows only its own styles. */
export function runReportHtml(run, { bodies = false, onlyFailed = false, note = '' } = {}) {
  const e = (x) => escapeHtml(String(x ?? ''));
  const st = runStats(run);
  const when = run.startedAt ? new Date(run.startedAt) : new Date();
  const facts = [
    run.environment ? ['Environment', run.environment] : null,
    run.folder ? ['Folder', run.folder] : null,
    run.dataFile ? ['Data file', `${run.dataFile.name} (${run.dataFile.rows} row${run.dataFile.rows === 1 ? '' : 's'})`] : null,
    ['Iterations', run.iterations ?? 1],
    ['Started', when.toLocaleString()],
    run.durationMs != null ? ['Duration', fmtMs(run.durationMs)] : null,
  ].filter(Boolean);
  const card = (label, big, tone, lines) => `<section data-card${tone ? ` data-tone="${tone}"` : ''}><h3>${e(label)}</h3><p data-big>${e(big)}</p>${lines.map((l) => `<p>${e(l)}</p>`).join('')}</section>`;
  const statusTone = (s) => (s == null ? 'err' : s >= 500 ? 'err' : s >= 400 ? 'warn' : s >= 300 ? 'redirect' : 'ok');
  const kv = (hs) => (hs.length ? `<table>${hs.map(([k, v]) => `<tr><th>${e(k)}</th><td>${e(v)}</td></tr>`).join('')}</table>` : '<p data-muted>No headers</p>');
  const pre = (t) => (t ? `<pre>${e(t)}</pre>` : '<p data-muted>No body</p>');
  const items = run.results.map((r, i) => {
    if (onlyFailed && !(r.error || r.tests.some((t) => t.passed === false))) return '';
    const pr = publicResult(r, bodies);
    const status = r.skipped ? '<span data-pill data-tone="muted">Skipped</span>'
      : r.error ? '<span data-pill data-tone="err">Not sent</span>'
        : `<span data-pill data-tone="${statusTone(r.status)}">${e(`${r.status} ${r.reason || ''}`.trim())}</span>`;
    const where = [`#${i + 1}`, `Iteration ${r.iteration}`, r.dataRow != null ? `Data row ${r.dataRow}` : null,
      r.timeMs != null ? fmtMs(r.timeMs) : null, r.size != null ? fmtSize(r.size) : null].filter(Boolean).join(' · ');
    const tests = r.tests.length ? `<ul>${r.tests.map((t) => {
      const [tone, word] = t.passed === true ? ['ok', 'Pass'] : t.passed === false ? ['err', 'Fail'] : ['muted', 'Skip'];
      return `<li><span data-pill data-tone="${tone}">${word}</span> <span>${e(t.name)}</span>${t.passed === false && t.error ? `<span data-msg>${e(t.error)}</span>` : ''}</li>`;
    }).join('')}</ul>` : '<p data-muted>No tests</p>';
    const notes = [...(r.error ? [['err', r.error]] : []), ...r.warnings.map((w) => ['warn', w]), ...r.logs.map((l) => ['warn', l])]
      .map(([tone, t]) => `<p data-note data-tone="${tone}">${e(t)}</p>`).join('');
    const detail = bodies ? `<details><summary>Request headers and body</summary>${pr.request ? kv(pr.request.headers) + pre(pr.request.body) : '<p data-muted>Not kept</p>'}</details>`
      + `<details><summary>Response headers and body</summary>${pr.response ? kv(pr.response.headers) + pre(pr.response.body) : '<p data-muted>No response</p>'}</details>` : '';
    const failed = r.error || r.tests.some((t) => t.passed === false);
    return `<article${failed ? ' data-failed' : ''}><header><span data-method="${e(r.method)}">${e(r.method)}</span> <h3>${e(r.name)}</h3>${r.path.length ? ` <span data-muted>${e(r.path.join(' / '))}</span>` : ''} ${status}</header>`
      + `<p data-url><code>${e(pr.url)}</code></p><p data-muted>${e(where)}</p>${notes}${tests}${detail}</article>`;
  }).filter(Boolean).join('\n');
  const statusLine = Object.entries(st.classes).filter(([, n]) => n).map(([k, n]) => `${n} × ${k}`).join(' · ') || 'No responses';
  const title = `${run.collection || 'Collection'}: run report`;
  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<meta name="generator" content="ApiMan">
<title>${e(title)}</title>
<style>
:root { --bg: #eef1f4; --panel: #fbfcfd; --line: #d6dce2; --ink: #17212b; --muted: #5b6875; --sunken: #e5e9ee;
  --ok: #1b7044; --warn: #a04c00; --err: #c2352b; --redirect: #756000; color-scheme: light dark; }
@media (prefers-color-scheme: dark) { :root { --bg: #12171d; --panel: #181f27; --line: #29333f; --ink: #dce3ea; --muted: #8b99a8; --sunken: #0f141a;
  --ok: #4cc38a; --warn: #f59b45; --err: #ff6b5e; --redirect: #e3c54f; } }
* { box-sizing: border-box; }
body { margin: 0; padding: 24px 16px 48px; background: var(--bg); color: var(--ink); font: 14px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }
main { max-width: 1080px; margin: 0 auto; }
h1 { font-size: 24px; margin: 0 0 4px; overflow-wrap: anywhere; }
h2 { font-size: 16px; margin: 32px 0 12px; }
h3 { font-size: 14px; margin: 0; display: inline; overflow-wrap: anywhere; }
code, pre, [data-method] { font-family: ui-monospace, "SF Mono", Menlo, Consolas, monospace; font-size: 12.5px; }
dl { display: flex; flex-wrap: wrap; gap: 4px 20px; margin: 8px 0 0; color: var(--muted); }
dl div { display: flex; gap: 6px; } dt::after { content: ":"; } dd { margin: 0; color: var(--ink); overflow-wrap: anywhere; }
[data-cards] { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px; margin-top: 20px; }
[data-card] { background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 12px 16px; }
[data-card] h3 { display: block; font-size: 12px; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); }
[data-card] p { margin: 2px 0 0; color: var(--muted); } [data-card] p[data-big] { font-size: 22px; font-weight: 600; color: var(--ink); }
[data-card][data-tone="err"] p[data-big] { color: var(--err); } [data-card][data-tone="ok"] p[data-big] { color: var(--ok); }
article { background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 12px 16px; margin-bottom: 10px; }
article[data-failed] { border-left: 4px solid var(--err); }
article header { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 8px; }
article p { margin: 6px 0 0; }
[data-url] code { overflow-wrap: anywhere; }
[data-muted] { color: var(--muted); }
[data-method] { font-weight: 600; }
[data-pill] { display: inline-block; border-radius: 999px; padding: 0 8px; font-size: 12px; font-weight: 600; border: 1px solid currentColor; }
[data-tone="ok"] { color: var(--ok); } [data-tone="warn"] { color: var(--warn); } [data-tone="err"] { color: var(--err); }
[data-tone="redirect"] { color: var(--redirect); } [data-tone="muted"] { color: var(--muted); }
[data-card][data-tone] { color: inherit; }
[data-note] { overflow-wrap: anywhere; }
ul { list-style: none; padding: 0; margin: 8px 0 0; }
li { display: flex; flex-wrap: wrap; gap: 2px 8px; padding: 3px 0; border-top: 1px solid var(--line); overflow-wrap: anywhere; }
li [data-msg] { flex-basis: 100%; color: var(--err); font-size: 13px; padding-left: 4px; }
details { margin-top: 8px; } summary { cursor: pointer; color: var(--muted); }
table { border-collapse: collapse; width: 100%; margin-top: 6px; font-size: 12.5px; }
th, td { text-align: left; vertical-align: top; padding: 3px 8px; border-top: 1px solid var(--line); overflow-wrap: anywhere; }
th { width: 30%; font-weight: 600; }
pre { background: var(--sunken); border-radius: 6px; padding: 8px 12px; overflow: auto; max-height: 480px; white-space: pre-wrap; overflow-wrap: anywhere; margin: 6px 0 0; }
footer { margin-top: 32px; color: var(--muted); font-size: 12px; }
</style></head>
<body><main>
<h1>${e(run.collection || 'Collection')}</h1>
<p data-muted>ApiMan run report</p>
<dl>${facts.map(([k, v]) => `<div><dt>${e(k)}</dt><dd>${e(v)}</dd></div>`).join('')}</dl>
${run.error ? `<p data-note data-tone="err">Run stopped: ${e(run.error)}</p>` : run.stopped ? '<p data-note data-tone="warn">The run was stopped before the end.</p>' : ''}
<div data-cards>
${card('Requests', st.requests, st.errors ? 'err' : '', [`${st.sent} sent`, ...(st.errors ? [`${st.errors} not sent`] : []), ...(st.skipped ? [`${st.skipped} skipped`] : [])])}
${card('Assertions', `${st.pass} / ${st.pass + st.fail}`, st.fail ? 'err' : st.pass ? 'ok' : '', [`${st.pass} passed, ${st.fail} failed`, ...(st.skippedTests ? [`${st.skippedTests} skipped`] : [])])}
${card('Time', fmtMs(st.totalMs), '', [`Average ${st.avgMs != null ? fmtMs(st.avgMs) : '–'} per request`])}
${card('Status classes', statusLine, '', [])}
</div>
<h2>Requests</h2>
${note ? `<p data-note data-tone="warn">${e(note)}</p>` : ''}
${items || '<p data-muted>No requests ran.</p>'}
<footer>${bodies ? 'Headers and bodies included; secret headers (Authorization, Cookie, tokens, secrets, passwords, API keys) are masked.' : 'Headers and bodies are not included.'} Secret-looking URL query values are masked.</footer>
</main></body></html>
`;
}
/** The HTML report within maxBytes (UTF-8): without bodies if needed, then only the requests that failed. */
export const REPORT_HTML_MAX = 50 * 1024 * 1024;
export function reportWithin(run, bodies, maxBytes) {
  const size = (t) => new Blob([t]).size;
  let html = runReportHtml(run, { bodies });
  if (size(html) <= maxBytes) return html;
  if (bodies) { html = runReportHtml(run, { bodies: false, note: 'Headers and bodies were left out: with them the report would be too large.' }); if (size(html) <= maxBytes) return html; }
  return runReportHtml(run, { bodies: false, onlyFailed: true, note: 'Only the requests that failed are listed: the full report would be too large.' });
}
export function runReportJson(run, { bodies = false } = {}) {
  const st = runStats(run);
  return JSON.stringify({
    collection: run.collection, environment: run.environment || null, folder: run.folder || null,
    dataFile: run.dataFile || null, iterations: run.iterations, startedAt: run.startedAt, seconds: run.durationMs != null ? run.durationMs / 1000 : null,
    passed: st.pass, failed: st.fail, requestErrors: st.errors, skippedRequests: st.skipped, stopped: !!run.stopped,
    ...(run.error ? { error: run.error } : {}),
    results: run.results.map((r) => publicResult(r, bodies)),
  }, null, 2);
}
/** JUnit XML (CI test tabs): one testsuite per request run, labelled with its iteration and data row. */
export function runReportJunit(run) {
  const x = (s) => String(s ?? '').replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/g, '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&apos;' }[c]));
  const tot = { tests: 0, failures: 0, errors: 0, skipped: 0, time: 0 };
  const multi = (run.iterations || 1) > 1;
  const suites = run.results.map((r) => {
    const secs = (r.timeMs || 0) / 1000;
    const label = [...r.path, r.name].join(' / ') + (multi || r.dataRow != null ? ` (iteration ${r.iteration}${r.dataRow != null ? `, data row ${r.dataRow}` : ''})` : '');
    const classname = [...r.path, r.name].map((p) => String(p).replace(/[^\w-]+/g, '_')).join('.') || 'request';
    const cases = [];
    let failures = 0, errors = 0, skipped = 0;
    if (r.error) { errors++; cases.push(`<testcase classname="${x(classname)}" name="${x(`${r.method} request`)}" time="${secs.toFixed(3)}"><error message="${x(r.error.slice(0, 500))}">${x(r.error)}</error></testcase>`); }
    for (const t of r.tests) {
      if (t.passed === false) { failures++; cases.push(`<testcase classname="${x(classname)}" name="${x(t.name)}" time="0"><failure message="${x((t.error || 'failed').slice(0, 500))}">${x(t.error || 'failed')}</failure></testcase>`); }
      else if (t.passed === null) { skipped++; cases.push(`<testcase classname="${x(classname)}" name="${x(t.name)}" time="0"><skipped/></testcase>`); }
      else cases.push(`<testcase classname="${x(classname)}" name="${x(t.name)}" time="0"/>`);
    }
    if (r.skipped && !cases.length) { skipped++; cases.push(`<testcase classname="${x(classname)}" name="${x(`${r.method} request`)}" time="0"><skipped message="pm.execution.skipRequest()"/></testcase>`); }
    if (!cases.length) cases.push(`<testcase classname="${x(classname)}" name="${x(`${r.method} responded ${r.status}`)}" time="${secs.toFixed(3)}"/>`);
    tot.tests += cases.length; tot.failures += failures; tot.errors += errors; tot.skipped += skipped; tot.time += secs;
    const props = `<properties><property name="iteration" value="${r.iteration}"/>${r.dataRow != null ? `<property name="dataRow" value="${r.dataRow}"/>` : ''}<property name="url" value="${x(maskUrl(r.url))}"/></properties>`;
    return `  <testsuite name="${x(label)}" tests="${cases.length}" failures="${failures}" errors="${errors}" skipped="${skipped}" time="${secs.toFixed(3)}">\n    ${props}\n    ${cases.join('\n    ')}\n  </testsuite>`;
  });
  return `<?xml version="1.0" encoding="utf-8"?>\n<testsuites name="${x(run.collection || 'Collection')}" tests="${tot.tests}" failures="${tot.failures}" errors="${tot.errors}" skipped="${tot.skipped}" time="${tot.time.toFixed(3)}">\n${suites.join('\n')}\n</testsuites>\n`;
}
