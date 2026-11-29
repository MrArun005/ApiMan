// Collection docs: one static HTML page for a collection (Postman's published docs, as a file you own: commit it, put it
// on GitHub Pages, send it).
// Pure: no DOM, and it imports only pure modules (tests/js loads it in Node).
// Every value is escaped; secret-looking headers, query values, auth and variable values never reach the page.
import { escapeHtml } from './util.js';
import { fromItem, isFolder } from './model.js';
import { REPORT_MASK, REPORT_SECRET_HEADER, REPORT_SECRET_PARAM } from './report.js';

const e = (x) => escapeHtml(String(x ?? ''));
// a variable's value is shown only when its name says it's an address and the value is a plain one (no user:password@,
// no query, no long token in the path); everything else is "(set your own)"
const SHOWN_VAR = /^(base_?url|url|host|hostname|base|domain|region|env|environment|version|api_?version|port|base_?path|path)$/i;
const plainAddress = (v) => { const t = String(v ?? ''); if (/[?#@]/.test(t) || /[A-Za-z0-9_-]{24,}/.test(t)) return false; return true; };
/** A key that names a secret: a header (Authorization, Cookie, tokens…) or a parameter (key, sig, auth…). */
const secretKey = (k) => REPORT_SECRET_HEADER.test(String(k)) || REPORT_SECRET_PARAM.test(String(k));
const isVar = (v) => /^\{\{.*\}\}$/.test(String(v));
const AUTH_NAMES = { inherit: 'Inherited from the folder or collection', noauth: 'None', bearer: 'Bearer token', basic: 'Basic (user name and password)',
  apikey: 'API key', oauth2: 'OAuth 2.0', digest: 'Digest', awsv4: 'AWS Signature', hawk: 'Hawk', ntlm: 'NTLM', unsupported: 'Other' };

/** Small Markdown → HTML: headings, lists, fenced and inline code, bold, italic, http(s) links. Escapes first. */
export function markdownHtml(src) {
  const lines = String(src || '').replace(/\r\n?/g, '\n').split('\n');
  const out = [];
  const inline = (t) => e(t)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, '$1<em>$2</em>')
    .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)"]+)\)/g, '<a href="$2" rel="noopener noreferrer">$1</a>');
  let list = null, code = null;
  const closeList = () => { if (list) { out.push(`</${list}>`); list = null; } };
  for (const line of lines) {
    if (code !== null) {
      if (/^```/.test(line)) { out.push(`<pre>${e(code.join('\n'))}</pre>`); code = null; } else code.push(line);
      continue;
    }
    if (/^```/.test(line)) { closeList(); code = []; continue; }
    const hd = /^(#{1,4})\s+(.*)$/.exec(line);
    if (hd) { closeList(); const n = Math.min(6, hd[1].length + 2); out.push(`<h${n}>${inline(hd[2])}</h${n}>`); continue; }
    const li = /^\s*(?:[-*]|(\d+)\.)\s+(.*)$/.exec(line);
    if (li) { const kind = li[1] ? 'ol' : 'ul'; if (list !== kind) { closeList(); out.push(`<${kind}>`); list = kind; } out.push(`<li>${inline(li[2])}</li>`); continue; }
    closeList();
    if (line.trim()) out.push(`<p>${inline(line)}</p>`);
  }
  closeList();
  if (code !== null) out.push(`<pre>${e(code.join('\n'))}</pre>`);
  return out.join('\n');
}

const maskQuery = (raw) => String(raw || '').replace(/^([a-z][a-z0-9+.-]*:\/\/)[^/@?#\s]*@/i, '$1').replace(/([?&])([^=&#]+)=([^&#]*)/g, (m, sep, k, v) => {
  let name = k;
  try { name = decodeURIComponent(k); } catch { /* keep it */ }
  return v && !/^\{\{.*\}\}$/.test(v) && REPORT_SECRET_PARAM.test(name) ? `${sep}${k}=${REPORT_MASK}` : m;
});
/** A raw body with secret-looking JSON fields (password, token, api_key…) masked; text that isn't JSON is kept. */
const maskBody = (raw) => {
  let data;
  try { data = JSON.parse(raw); } catch { return maskJsonish(raw); }
  let changed = false;
  const walk = (o) => {
    if (Array.isArray(o)) return o.map(walk);
    if (!o || typeof o !== 'object') return o;
    return Object.fromEntries(Object.entries(o).map(([k, v]) => {
      if (secretKey(k) && (typeof v === 'string' || typeof v === 'number') && !isVar(v)) { changed = true; return [k, REPORT_MASK]; }
      return [k, walk(v)];
    }));
  };
  const out = walk(data);
  return changed ? JSON.stringify(out, null, 2) : raw;
};
const maskValue = (k, v) => (secretKey(k) && v && !isVar(v) ? REPORT_MASK : String(v ?? ''));
/** Text that isn't valid JSON (an unquoted {{variable}} in it, say): "secret": "value" and "secret": 123 masked by pattern. */
function maskJsonish(raw) {
  return String(raw).replace(/("([^"\\]*)"\s*:\s*)("(?:[^"\\]|\\.)*"|-?\d[\d.eE+-]*)/g, (m, lead, k, v) => (secretKey(k) && !isVar(v.replace(/^"|"$/g, '')) ? `${lead}"${REPORT_MASK}"` : m));
}
const slug = (s, used) => {
  const base = String(s).toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 60) || 'request';
  let id = base, n = 2;
  while (used.has(id)) id = `${base}-${n++}`;
  used.add(id);
  return id;
};
const table = (head, rows) => (rows.length ? `<table><thead><tr>${head.map((x) => `<th>${e(x)}</th>`).join('')}</tr></thead><tbody>${
  rows.map((r) => `<tr>${r.map((c, i) => `<td${i === 1 ? ' data-code' : ''}>${e(c)}</td>`).join('')}</tr>`).join('')}</tbody></table>` : '');

function curlFor(ed) {
  const q = (s) => `'${String(s).replace(/'/g, "'\\''")}'`;
  const parts = [`curl -X ${ed.method} ${q(maskQuery(ed.url))}`];
  for (const hd of ed.headers.filter((x) => x.key && !x.disabled)) parts.push(`  -H ${q(`${hd.key}: ${maskValue(hd.key, hd.value)}`)}`);
  if (ed.auth.type === 'bearer') parts.push(`  -H ${q('Authorization: Bearer {{token}}')}`);
  if (ed.auth.type === 'basic') parts.push(`  -u ${q('{{username}}:{{password}}')}`);
  const b = ed.body;
  if (b.mode === 'raw' && b.raw) parts.push(`  --data-raw ${q(maskBody(b.raw))}`);
  if (b.mode === 'urlencoded') for (const x of b.urlencoded.filter((y) => y.key && !y.disabled)) parts.push(`  --data-urlencode ${q(`${x.key}=${maskValue(x.key, x.value)}`)}`);
  if (b.mode === 'formdata') for (const x of b.formdata.filter((y) => y.key && !y.disabled)) parts.push(`  -F ${q(x.type === 'file' ? `${x.key}=@file` : `${x.key}=${maskValue(x.key, x.value)}`)}`);
  if (b.mode === 'graphql') parts.push(`  --data-raw ${q(JSON.stringify({ query: b.gqlQuery, ...(b.gqlVars ? { variables: maskBody(b.gqlVars) } : {}) }))}`);
  return parts.join(' \\\n');
}

function bodyHtml(b) {
  if (b.mode === 'raw' && b.raw) return `<h4>Body <span data-muted>${e(b.lang || 'raw')}</span></h4><pre>${e(maskBody(b.raw))}</pre>`;
  if (b.mode === 'urlencoded' && b.urlencoded.length) return `<h4>Body <span data-muted>form, URL-encoded</span></h4>${table(['Field', 'Value', 'Description'], b.urlencoded.filter((x) => x.key).map((x) => [x.key, maskValue(x.key, x.value), x.description || '']))}`;
  if (b.mode === 'formdata' && b.formdata.length) return `<h4>Body <span data-muted>multipart form</span></h4>${table(['Field', 'Value', 'Type'], b.formdata.filter((x) => x.key).map((x) => [x.key, x.type === 'file' ? '(a file)' : maskValue(x.key, x.value), x.type]))}`;
  if (b.mode === 'file') return '<h4>Body</h4><p data-muted>A file.</p>';
  if (b.mode === 'graphql') return `<h4>Body <span data-muted>GraphQL</span></h4><pre>${e(b.gqlQuery)}</pre>${b.gqlVars ? `<pre>${e(maskBody(b.gqlVars))}</pre>` : ''}`;
  return '';
}

/** The whole page. collection: Postman v2.1 JSON. opts.generated: a date string for the footer. */
export function collectionDocsHtml(collection, { generated = '' } = {}) {
  const info = collection.info || {};
  const name = String(info.name || 'API');
  const used = new Set();
  const nav = [], sections = [];
  let count = 0;
  const walk = (items, depth, trail) => {
    for (const it of Array.isArray(items) ? items : []) {
      if (!it || typeof it !== 'object') continue;
      if (isFolder(it)) {
        const id = slug(`folder ${[...trail, it.name].join(' ')}`, used);
        nav.push(`<li data-folder style="--depth:${depth}"><a href="#${id}">${e(it.name)}</a></li>`);
        const desc = typeof it.description === 'string' ? it.description : it.description && it.description.content;
        sections.push(`<section id="${id}" data-folder-head><h2>${e([...trail, it.name].join(' / '))}</h2>${desc ? markdownHtml(desc) : ''}</section>`);
        walk(it.item, depth + 1, [...trail, it.name]);
        continue;
      }
      count++;
      const ed = fromItem(it);
      const id = slug(`${ed.method} ${ed.name}`, used);
      nav.push(`<li style="--depth:${depth}"><a href="#${id}"><span data-method="${e(ed.method)}">${e(ed.method)}</span> ${e(ed.name)}</a></li>`);
      const params = ed.params.filter((p) => p.key && !p.disabled).map((p) => [p.key, maskValue(p.key, p.value), p.description || '']);
      const pathVars = (ed.pathVars || []).filter((p) => p.key).map((p) => [`:${p.key}`, maskValue(p.key, p.value), p.description || '']);
      const headers = ed.headers.filter((x) => x.key && !x.disabled).map((x) => [x.key, maskValue(x.key, x.value), x.description || '']);
      const examples = (Array.isArray(it.response) ? it.response : []).filter((r) => r && typeof r === 'object').map((r) => {
        const code = Number(r.code) || 0;
        const tone = code >= 500 ? 'err' : code >= 400 ? 'warn' : 'ok';
        const hs = (Array.isArray(r.header) ? r.header : []).filter((x) => x && x.key).map((x) => [x.key, maskValue(x.key, x.value)]);
        return `<details><summary><span data-pill data-tone="${tone}">${e(code || '–')}</span> ${e(r.name || '')}</summary>${hs.length ? table(['Header', 'Value'], hs) : ''}${r.body ? `<pre>${e(maskBody(String(r.body)))}</pre>` : '<p data-muted>No body</p>'}</details>`;
      });
      sections.push(`<article id="${id}"><header><span data-method="${e(ed.method)}">${e(ed.method)}</span> <h3>${e(ed.name)}</h3></header>
<p data-url><code>${e(maskQuery(ed.url))}</code></p>
${ed.docs ? `<div data-desc>${markdownHtml(ed.docs)}</div>` : ''}
<dl><div><dt>Auth</dt><dd>${e(AUTH_NAMES[ed.auth.type] || ed.auth.type)}</dd></div></dl>
${pathVars.length ? `<h4>Path variables</h4>${table(['Name', 'Example', 'Description'], pathVars)}` : ''}
${params.length ? `<h4>Query parameters</h4>${table(['Name', 'Example', 'Description'], params)}` : ''}
${headers.length ? `<h4>Headers</h4>${table(['Name', 'Value', 'Description'], headers)}` : ''}
${bodyHtml(ed.body)}
<h4>Example request</h4><pre>${e(curlFor(ed))}</pre>
${examples.length ? `<h4>Example responses</h4>${examples.join('\n')}` : ''}
</article>`);
    }
  };
  walk(collection.item, 0, []);
  const vars = (Array.isArray(collection.variable) ? collection.variable : []).filter((v) => v && v.key && v.disabled !== true);
  const varRows = vars.map((v) => [String(v.key), SHOWN_VAR.test(String(v.key)) && v.type !== 'secret' && plainAddress(v.value) ? String(v.value ?? '') : '(set your own)']);
  const desc = typeof info.description === 'string' ? info.description : info.description && info.description.content;
  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<meta name="generator" content="ApiMan">
<title>${e(name)}: API docs</title>
<style>
:root { --bg: #f6f6fb; --panel: #fff; --line: rgb(79 70 229 / .10); --ink: #16151f; --muted: #646280; --sunken: #efeff7; --accent: #4338ca;
  --ok: #13795b; --warn: #b1530a; --err: #c42b3c; --get: #0b6a80; --post: #7c3aed; --put: #b1530a; --patch: #9a6700; --delete: #c42b3c; color-scheme: light dark; }
@media (prefers-color-scheme: dark) { :root { --bg: #0c0c13; --panel: #12121b; --line: rgb(165 180 252 / .10); --ink: #ececf5; --muted: #9c9ab4; --sunken: #1e1e2d; --accent: #a5b4fc;
  --ok: #4ade80; --warn: #fbbf24; --err: #f87171; --get: #22d3ee; --post: #a78bfa; --put: #fbbf24; --patch: #facc15; --delete: #f87171; } }
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--ink); font: 14px/1.55 system-ui, -apple-system, "Segoe UI", sans-serif; }
a { color: var(--accent); }
[data-wrap] { display: grid; grid-template-columns: minmax(220px, 280px) minmax(0, 1fr); min-height: 100vh; }
nav { position: sticky; top: 0; align-self: start; max-height: 100vh; overflow: auto; padding: 24px 12px 24px 20px; }
nav strong { display: block; font-size: 15px; margin: 0 0 12px; overflow-wrap: anywhere; }
nav ul { list-style: none; margin: 0; padding: 0; }
nav li { padding-left: calc(var(--depth) * 12px); }
nav li a { display: block; padding: 4px 8px; border-radius: 6px; color: var(--ink); text-decoration: none; font-size: 13px; overflow-wrap: anywhere; }
nav li a:hover { background: var(--sunken); }
nav li[data-folder] a { color: var(--muted); font-weight: 600; margin-top: 8px; }
main { padding: 24px 32px 64px; max-width: 980px; }
h1 { font-size: 26px; margin: 0 0 6px; letter-spacing: -0.01em; overflow-wrap: anywhere; }
h2 { font-size: 18px; margin: 36px 0 8px; overflow-wrap: anywhere; }
h3 { font-size: 16px; margin: 0; display: inline; overflow-wrap: anywhere; }
h4 { font-size: 12px; text-transform: none; color: var(--muted); margin: 18px 0 6px; font-weight: 600; }
article { background: var(--panel); border-radius: 12px; box-shadow: 0 1px 2px rgb(30 27 75 / .05), 0 0 0 1px var(--line); padding: 18px 20px; margin: 14px 0; scroll-margin-top: 16px; }
article header { display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; }
code, pre, [data-method], td[data-code] { font-family: ui-monospace, "SF Mono", Menlo, Consolas, monospace; font-size: 12.5px; }
[data-method] { font-weight: 700; font-size: 11.5px; }
[data-method="GET"] { color: var(--get); } [data-method="POST"] { color: var(--post); } [data-method="PUT"] { color: var(--put); }
[data-method="PATCH"] { color: var(--patch); } [data-method="DELETE"] { color: var(--delete); }
[data-url] code { display: block; margin-top: 8px; padding: 8px 12px; background: var(--sunken); border-radius: 8px; overflow-wrap: anywhere; }
[data-muted] { color: var(--muted); font-weight: 400; }
dl { display: flex; flex-wrap: wrap; gap: 4px 20px; margin: 10px 0 0; color: var(--muted); }
dl div { display: flex; gap: 6px; } dt::after { content: ":"; } dd { margin: 0; color: var(--ink); }
table { border-collapse: collapse; width: 100%; font-size: 13px; }
th, td { text-align: left; vertical-align: top; padding: 6px 10px 6px 0; border-bottom: 1px solid var(--line); overflow-wrap: anywhere; }
th { color: var(--muted); font-weight: 600; font-size: 12px; }
pre { background: var(--sunken); border-radius: 8px; padding: 10px 12px; overflow: auto; max-height: 420px; white-space: pre-wrap; overflow-wrap: anywhere; margin: 6px 0 0; }
details { margin-top: 8px; border-radius: 8px; } summary { cursor: pointer; padding: 4px 0; }
[data-pill] { display: inline-block; min-width: 3.2em; text-align: center; border-radius: 999px; padding: 0 8px; font-size: 12px; font-weight: 700; }
[data-tone="ok"] { color: var(--ok); background: color-mix(in srgb, var(--ok) 13%, transparent); }
[data-tone="warn"] { color: var(--warn); background: color-mix(in srgb, var(--warn) 13%, transparent); }
[data-tone="err"] { color: var(--err); background: color-mix(in srgb, var(--err) 13%, transparent); }
footer { margin-top: 40px; color: var(--muted); font-size: 12px; }
@media (max-width: 760px) { [data-wrap] { grid-template-columns: minmax(0, 1fr); } nav { position: static; max-height: none; padding: 16px; } main { padding: 8px 16px 48px; } }
</style></head>
<body><div data-wrap>
<nav aria-label="Requests"><strong>${e(name)}</strong><ul>${nav.join('')}</ul></nav>
<main>
<h1>${e(name)}</h1>
<p data-muted>${count} request${count === 1 ? '' : 's'}${info.version ? ` · version ${e(typeof info.version === 'string' ? info.version : '')}` : ''}</p>
${desc ? markdownHtml(desc) : ''}
${varRows.length ? `<h2>Variables</h2><p data-muted>Set these in your environment; the requests below use them as {{name}}.</p>${table(['Name', 'Value'], varRows)}` : ''}
${sections.join('\n')}
<footer>Made with ApiMan${generated ? ` on ${e(generated)}` : ''}. Secret-looking values (tokens, passwords, API keys, cookies) are left out.</footer>
</main></div></body></html>
`;
}
