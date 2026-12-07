// The response pane: body views, find, point-and-click tests.
import { $, $$, MOD, h, icon, refreshEditors } from './dom.js';
import { REASONS, cx, fmtMs, fmtSize, parseCookies, parseSse } from './util.js';
import { toast, ui } from './ui.js';
import { backend, state } from './state.js';
import { cur, markDirty } from './tabs.js';
import { showMenu } from './menus.js';
import { codeEditor, renderCounts, renderScripts, switchPane } from './editor.js';
import { renderDiff, saveBody } from './diff-view.js';
import { isWsUrl, renderWs } from './ws.js';
import { ask } from './dialog.js';
import { openCookies } from './settings.js';

// ---------- response ----------
/** Collapse every top-level block of the response viewer (its keys stay in view), or expand them all again. */
export function toggleFoldResponse() {
  const cm = $('#respBody .CodeMirror')?.CodeMirror;
  if (!cm || !cm.getOption('foldGutter') || !cm.foldCode) { toast('Collapse works on a JSON or XML response in the Pretty view.', 'muted'); return; }
  const folded = cm.getAllMarks().some((m) => m.__isFold);
  if (folded) cm.execCommand('unfoldAll');
  else {
    const depth = (text) => text.search(/\S/);
    let top = Infinity; // the indent of the root's children: the first indented line
    cm.eachLine((l) => { const d = depth(l.text); if (d > 0 && d < top) top = d; });
    cm.operation(() => { for (let i = cm.lastLine(); i >= cm.firstLine(); i--) if (depth(cm.getLine(i)) === top) cm.foldCode({ line: i, ch: 0 }, null, 'fold'); });
  }
  setFoldLabel(!folded);
}
function setFoldLabel(folded) {
  const btn = $('#btnFoldBody'); if (!btn) return;
  const text = folded ? 'Expand' : 'Collapse';
  btn.setAttribute('aria-label', text);
  btn.replaceChildren(icon(folded ? 'unfoldAll' : 'foldAll'), h('span', { class: 'lbl' }, text));
}

export function renderResponse() {
  setFoldLabel(false); // a new view starts expanded
  const t = cur();
  const status = $('#respStatus');
  const wsMode = !t.sending && (t.ws || isWsUrl(t.ed.url));
  $('#btnSend').textContent = wsMode ? (t.ws && t.ws.state !== 'closed' ? 'Disconnect' : 'Connect') : t.sending ? (t.streamStop ? 'Stop' : 'Cancel') : 'Send';
  if (t.ws && isWsUrl(t.ed.url)) { renderWs(t); renderDiff(); return; }
  const stale = !!(t.sending && !t.out && t.prevOut && t.prevOut.res); // keep the last response visible while sending
  const out = t.out || (stale ? t.prevOut : null);
  queueMicrotask(() => {
    $('#respBody').classList.toggle('stale', stale);
    if (stale) status.replaceChildren(h('span', { class: 'sending' }, 'Sending… ', h('b', { class: 'elapsed' }, '0.0 s')));
  });
  $('#btnSend').classList.toggle('busy', !!t.sending);
  const clearCounts = () => { for (const id of ['#cntRHeaders', '#cntRCookies', '#cntRTests', '#cntRDiff', '#cntRConsole']) $(id).textContent = ''; };
  if ((t.sending && !stale) || !out) {
    status.replaceChildren(t.sending ? h('span', { class: 'sending' }, 'Sending… ', h('b', { class: 'elapsed' }, '0.0 s')) : '');
    clearCounts();
    t.respTab = 'rbody';
    switchPane('#respTabs', 'rbody');
    $('#respTools').hidden = !t.sending; // "Sending..." shows where the status will appear
    $('#respTools').classList.add('no-body');
    if (t.sending && t.live != null) { // a stream coming in: its events so far, newest at the bottom
      status.replaceChildren(h('span', { class: 'sending' }, 'Streaming… ', h('b', { class: 'elapsed' }, '0.0 s')));
      const log = sseView(t.live, true);
      $('#respBody').replaceChildren(log);
      log.scrollTop = log.scrollHeight;
      renderDiff();
      return;
    }
    $('#respBody').replaceChildren(t.sending
      ? ui.emptyPane({ title: 'Waiting for the response…', text: `${t.ed.method} ${t.ed.url || 'this request'}` })
      : ui.emptyPane({ icon: 'send', title: 'No response yet', text: 'Send the request to see its response here.',
        shortcuts: [[[MOD, 'Enter'], 'Send'], [[MOD, 'S'], 'Save'], [[MOD, 'F'], 'Find in the response']] }));
    renderDiff();
    return;
  }
  const res = out.res;
  const hasRes = res && !out.error;
  status.replaceChildren(...(hasRes ? [
    h('span', { title: `${res.status} ${res.reason || REASONS[res.status] || ''}, ${fmtMs(res.timeMs)}, ${fmtSize(res.size)}` },
      ui.status(res.status, { label: [String(res.status), h('span', { class: 'm-reason' }, ` ${res.reason || REASONS[res.status] || ''}`)] })),
    h('span', { class: 'm-time', title: 'Time' }, ui.value(fmtMs(res.timeMs))),
    h('span', { class: 'm-size', title: 'Size' }, ui.value(fmtSize(res.size)), res.truncated ? ' (truncated)' : ''),
    ...(out.wire && res.finalUrl && res.finalUrl !== out.wire.url ? [ui.pill('Redirected', '', { title: res.finalUrl })] : []),
  ] : [ui.status(null)]));
  const notes = [
    ...(out.error ? [ui.note(out.error, 'err')] : []),
    ...(out.warnings || []).map((w) => ui.note(w, 'warn')),
  ];
  const tests = out.tests || [];
  const failed = tests.filter((x) => x.passed === false).length;
  const passed = tests.filter((x) => x.passed === true).length;
  $('#cntRHeaders').textContent = hasRes ? String(res.headers.length) : '';
  const cookies = hasRes ? parseCookies(res.headers) : [];
  $('#cntRCookies').textContent = cookies.length ? String(cookies.length) : '';
  const ct = $('#cntRTests');
  ct.textContent = tests.length ? `${passed}/${tests.length}` : '';
  ct.className = cx('count', failed ? 'err' : tests.length && 'ok');
  $('#cntRConsole').textContent = out.logs && out.logs.length ? String(out.logs.length) : '';
  switchPane('#respTabs', t.respTab);

  // body
  $('#respTools').hidden = false;
  $('#respTools').classList.toggle('no-body', !hasRes);
  const previewable = hasRes && (/html|xml|svg/.test(contentType(res)) || (res.binary && /^image\//.test(contentType(res))) || (!res.binary && !!res.body));
  const view = t.bodyView === 'preview' && !previewable ? 'pretty' : t.bodyView; // nothing to preview: show Pretty, keep the choice for HTML
  $$('#respTools .seg-btn').forEach((b) => { const on = b.dataset.view === view; b.classList.toggle('on', on); b.setAttribute('aria-checked', String(on)); });
  const pv = $('#respTools [data-view="preview"]');
  pv.disabled = false;
  pv.setAttribute('aria-disabled', String(!previewable));
  pv.title = previewable ? '' : 'Preview shows HTML, images and text; this response has none.';
  clearFind();
  if (!$('#findBar').hidden) setTimeout(() => runFind(0), 0); // keep the open Find bar in sync with the new response
  $('#respBody').replaceChildren(...notes, ...(hasRes ? [bodyView(res, view)] : []));
  // headers
  $('#respHeaders').replaceChildren(...(hasRes ? [h('thead', null, h('tr', null, h('th', null, 'Name'), h('th', null, 'Value'))),
    h('tbody', null, res.headers.map(([k, v]) => h('tr', null, h('td', null, k), h('td', { class: 'mono' }, v))))] : []));
  // cookies
  $('#respCookies').replaceChildren(cookies.length
    ? h('table', { class: 'grid' }, h('thead', null, h('tr', null, ...['Name', 'Value', 'Domain', 'Path', 'Expires', 'Flags'].map((x) => h('th', null, x)))),
      h('tbody', null, cookies.map((c) => h('tr', null, h('td', null, c.name), h('td', { class: 'mono' }, c.value), h('td', null, c.domain || ''), h('td', null, c.path || ''), h('td', null, c.expires || ''), h('td', null, c.flags.join(', '))))))
    : ui.emptyPane({ title: 'No cookies', text: backend.mode === 'local' ? 'The response didn\'t set any.' : 'The response set none that browsers let pages read. Run ApiMan locally to see Set-Cookie headers.' }));
  if (backend.mode === 'local') $('#respCookies').append(ui.actions(ui.button({ label: 'Manage cookies…', size: 'small', onClick: () => openCookies() })));
  // tests
  $('#respTests').replaceChildren(tests.length
    ? h('div', null, ui.hint(`${passed} passed, ${failed} failed${tests.length - passed - failed ? `, ${tests.length - passed - failed} skipped` : ''}`),
      ...tests.map((x) => ui.result(x.passed === false ? 'err' : x.passed === null ? '' : 'ok', x.passed === false ? 'Fail' : x.passed === null ? 'Skip' : 'Pass', x.name, x.passed === false ? x.error : null)))
    : ui.emptyPane({ icon: 'check', title: 'No tests ran', text: 'Right-click a value in the JSON body to add a test for it, or write one in Scripts → Tests:',
      example: 'pm.test("Status is 200", () => {\n  pm.response.to.have.status(200);\n});' }));
  // console
  $('#respConsole').replaceChildren(...(stale ? [ui.emptyPane({ title: 'Sending…', text: 'This send\'s logs appear when it finishes.' })] : out.logs && out.logs.length
    ? out.logs.map((l) => ui.logLine(l.src || '', l.text, { error: 'err', warn: 'warn' }[l.level] || ''))
    : [ui.emptyPane({ title: 'Nothing logged', text: 'console.log() output from scripts appears here.' })]));
  renderDiff();
}

/** Small Markdown renderer for Docs: headings, lists, code, bold, italic, links. Builds DOM nodes, never HTML. */
export function renderMarkdown(src) {
  const inline = (text) => {
    const out = [];
    const re = /(`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*|\[[^\]]+\]\((https?:\/\/[^\s)]+)\))/g;
    let last = 0, m;
    while ((m = re.exec(text))) {
      out.push(text.slice(last, m.index));
      const t = m[0];
      if (t.startsWith('`')) out.push(h('code', { class: 'inline' }, t.slice(1, -1)));
      else if (t.startsWith('**')) out.push(h('strong', null, t.slice(2, -2)));
      else if (t.startsWith('*')) out.push(h('em', null, t.slice(1, -1)));
      else out.push(h('a', { href: m[2], target: '_blank', rel: 'noopener noreferrer' }, t.slice(1, t.indexOf(']'))));
      last = m.index + t.length;
    }
    out.push(text.slice(last));
    return out;
  };
  const blocks = [];
  const lines = String(src || '').split('\n');
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (line.startsWith('```')) {
      const code = [];
      for (i++; i < lines.length && !lines[i].startsWith('```'); i++) code.push(lines[i]);
      blocks.push(h('pre', { class: 'code-block' }, code.join('\n')));
    } else if (/^#{1,6}\s/.test(line)) {
      const level = line.match(/^#+/)[0].length;
      blocks.push(h(`h${Math.min(level + 2, 6)}`, null, ...inline(line.replace(/^#+\s/, ''))));
    } else if (/^\s*([-*]|\d+\.)\s/.test(line)) {
      const ordered = /^\s*\d+\./.test(line);
      const items = [];
      for (; i < lines.length && /^\s*([-*]|\d+\.)\s/.test(lines[i]); i++) items.push(h('li', null, ...inline(lines[i].replace(/^\s*([-*]|\d+\.)\s/, ''))));
      i--;
      blocks.push(h(ordered ? 'ol' : 'ul', null, ...items));
    } else if (line.trim()) {
      const para = [line];
      for (; i + 1 < lines.length && lines[i + 1].trim() && !/^(#|```|\s*([-*]|\d+\.)\s)/.test(lines[i + 1]); i++) para.push(lines[i + 1]);
      blocks.push(h('p', null, ...inline(para.join(' '))));
    }
  }
  return blocks.length ? blocks : [h('p', { class: 'hint' }, 'Nothing documented yet. Switch to Write to add notes.')];
}

/** Response HTML made inert for Preview: no refresh/redirect metas, <base>, links, forms or embedded frames. */
function inertHtml(html) {
  const doc = new DOMParser().parseFromString(String(html), 'text/html'); // parsing never runs scripts
  doc.querySelectorAll('meta[http-equiv], base, script, iframe, frame, frameset, object, embed, link').forEach((el) => el.remove());
  doc.querySelectorAll('[href]').forEach((el) => el.removeAttribute('href'));
  doc.querySelectorAll('form').forEach((el) => { el.removeAttribute('action'); el.setAttribute('onsubmit', 'return false'); });
  doc.querySelectorAll('*').forEach((el) => [...el.attributes].forEach((a) => {
    if (/^on/i.test(a.localName) || ['href', 'formaction', 'action', 'src', 'srcset', 'ping', 'background'].includes(a.localName.toLowerCase())) {
      if (a.localName.toLowerCase() === 'src' && /^data:image\//i.test(a.value)) return; // inline images may stay (CSP allows data: images)
      el.removeAttributeNode(a);
    }
  }));
  return doc.documentElement.outerHTML;
}

// ---------- Find in the response: a real toolbar row (never covers text), match count, previous/next ----------
const find = { marks: [], hits: [], i: -1 };
const findCm = () => { const el = $('#respBody .CodeMirror'); return el && el.CodeMirror; };
export function openFind() {
  const t = cur();
  if ($('#respTools .seg-btn.on')?.dataset.view === 'preview' && !$('#respTools').classList.contains('no-body')) { // search the source instead
    $('#respTools [data-view="raw"]').click();
    find.restoreView = 'preview'; // undone when Find closes: the user never chose Raw
    toast('Searching the Raw view; Preview comes back when you close Find.', 'muted');
    setTimeout(openFind, 0);
    return;
  }
  if (!findCm()) { toast(t && t.out && t.out.res ? 'This response has no text to search.' : 'Send the request first: Find searches the response body.'); return; }
  $('#findBar').hidden = false;
  $('#btnFindBody').setAttribute('aria-pressed', 'true');
  refreshEditors($('#pane-rbody'));
  $('#findInput').focus();
  $('#findInput').select();
  if ($('#findInput').value) runFind(0);
}
function clearFind() { find.marks.forEach((m) => m.clear()); if (find.current) find.current.clear(); find.current = null; find.marks = []; find.hits = []; find.i = -1; }
export function closeFind() {
  clearFind(); $('#findBar').hidden = true; $('#findCount').textContent = ''; $('#btnFindBody').setAttribute('aria-pressed', 'false');
  const cm = findCm(); if (cm) refreshEditors($('#pane-rbody'));
  if (find.restoreView) { const v = find.restoreView; find.restoreView = null; $(`#respTools [data-view="${v}"]`)?.click(); }
  $('#btnFindBody').focus(); // focus goes back to the opener
}
export function runFind(start) {
  clearFind();
  const cm = findCm();
  const q = $('#findInput').value;
  if (!cm || !q) { $('#findCount').textContent = ''; return; }
  const caseFold = $('#findCase').getAttribute('aria-pressed') !== 'true';
  const cur = cm.getSearchCursor(q, CodeMirror.Pos(0, 0), { caseFold });
  while (cur.findNext() && find.hits.length < 5000) find.hits.push({ from: cur.from(), to: cur.to() });
  find.marks = find.hits.map((m) => cm.markText(m.from, m.to, { className: 'cm-find' }));
  stepFind(0, start);
}
export function stepFind(dir, start = null) {
  const cm = findCm();
  const n = find.hits.length;
  if (!cm || !n) { $('#findCount').textContent = $('#findInput').value ? 'No matches' : ''; return; }
  find.i = start != null ? start : (find.i + dir + n) % n;
  if (find.current) find.current.clear();
  const hit = find.hits[find.i];
  find.current = cm.markText(hit.from, hit.to, { className: 'cm-find-current' });
  cm.scrollIntoView({ from: hit.from, to: hit.to }, Math.max(60, cm.getScrollInfo().clientHeight / 2 - 20)); // centred
  $('#findCount').textContent = `${find.i + 1} of ${n}${n >= 5000 ? '+' : ''}`;
}

export function contentType(res) {
  const f = res.headers.find(([k]) => k.toLowerCase() === 'content-type');
  return f ? f[1].toLowerCase() : '';
}

function bodyView(res, view) {
  const ct = contentType(res);
  if (view === 'preview') {
    if (res.binary && /^image\//.test(ct) && res.bodyBase64) return h('img', { class: 'preview', alt: 'Response image', src: `data:${ct.split(';')[0]};base64,${res.bodyBase64}` });
    if (!res.binary && (/html|xml|svg/.test(ct) || res.asHtml)) {
      // No scripts, no network: sandbox="" plus a CSP that only allows inline styles and data: images.
      const frame = h('iframe', { class: 'preview', sandbox: '', title: 'Response preview', referrerpolicy: 'no-referrer' });
      frame.srcdoc = `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:">${inertHtml(res.body)}`;
      return frame;
    }
    if (!res.binary && res.body) {
      return ui.emptyPane({ title: `Served as ${ct.split(';')[0] || 'text'}, not HTML`, text: 'Render it as HTML anyway, in the same sandbox (no scripts, no network)?',
        actions: [ui.button({ label: 'Render as HTML anyway', size: 'small', onClick: () => { res.asHtml = true; renderResponse(); } })] });
    }
    return ui.hint('Preview works for HTML and images. Use Pretty or Raw for this response.');
  }
  if (res.binary) {
    return h('div', { class: 'empty-state drop' }, h('p', null, `Binary response (${ct || 'unknown type'}, ${fmtSize(res.size)}).`),
      ui.button({ label: 'Download', size: 'small', onClick: saveBody }));
  }
  const text = res.body ?? '';
  if (!text) return ui.hint('The response body is empty.');
  const wrap = document.documentElement.dataset.wrap !== 'off'; // follows the Settings preview too
  const langOf = () => (/json/.test(ct) ? 'json' : /html/.test(ct) ? 'html' : /xml|svg/.test(ct) ? 'xml' : /javascript/.test(ct) ? 'javascript' : 'text');
  if (view === 'pretty' && /event-stream/.test(ct)) return sseView(text, false);
  if (view === 'pretty') {
    try {
      JSON.parse(text); // valid JSON only
      const pretty = prettyJson(text, Number(state.settings.tabSize) || 2);
      if (pretty.length > 2_000_000) return h('pre', { class: 'out' }, pretty); // keep very large bodies fast
      const viewer = codeEditor({ value: pretty, mode: 'json', readOnly: true, fold: true, wrap, label: 'Response body (right-click or the menu key on a value to add a test)', cls: 'fill' });
      if (viewer.cm) attachJsonActions(viewer.cm);
      return viewer;
    } catch { /* not JSON: show as-is below */ }
  }
  if (text.length > 2_000_000) return h('pre', { class: 'out' }, text);
  return codeEditor({ value: text, mode: view === 'pretty' ? langOf() : 'text', readOnly: true, fold: view === 'pretty', wrap, label: 'Response body', cls: 'fill' });
}

/** Server-Sent Events as a log: each event's name, then its data (JSON on one line). live: a fixed height that scrolls. */
function sseView(text, live) {
  const events = parseSse(text);
  const log = h('div', { class: cx('console', live && 'scroll'), role: 'log', 'aria-label': `${events.length} events`, tabindex: '0' });
  if (!events.length) log.append(ui.logLine('', 'Connected: waiting for the first event…', 'muted'));
  for (const ev of events.slice(-2000)) {
    let data = ev.data;
    try { data = JSON.stringify(JSON.parse(ev.data)); } catch { /* not JSON: as sent */ }
    log.append(ui.logLine(ev.event, data, ev.event === 'error' ? 'err' : ''));
  }
  return log;
}

/** Re-indent JSON text without parsing values, so 0.0, 1e3 and long integers stay exactly as the server sent them. */
export function prettyJson(text, indent) {
  let out = '', depth = 0, inStr = false;
  const nl = () => '\n' + ' '.repeat(depth * indent);
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (inStr) { out += c; if (c === '\\') out += text[++i] ?? ''; else if (c === '"') inStr = false; continue; }
    if (c === '"') { inStr = true; out += c; } else if (c === '{' || c === '[') {
      let j = i + 1; while (/\s/.test(text[j] || '')) j++;
      if (text[j] === (c === '{' ? '}' : ']')) { out += c + text[j]; i = j; continue; } // {} and [] stay on one line
      depth++; out += c + nl();
    } else if (c === '}' || c === ']') { depth--; out += nl() + c; } else if (c === ',') out += ',' + nl();
    else if (c === ':') out += ': ';
    else if (!/\s/.test(c)) out += c;
  }
  return out;
}
// ---------- point-and-click tests ----------
// Right-click (or the menu key / Shift+F10 on) any value in the Pretty JSON view: ApiMan writes the pm.test for it.
/** Path (keys and indexes) of the JSON value, or member key, at a character offset. The deepest match wins. */
function jsonPathAt(text, offset) {
  let i = 0, found = null;
  const n = text.length;
  const ws = () => { while (i < n && /\s/.test(text[i])) i++; };
  const str = () => { const s = i; i++; while (i < n && text[i] !== '"') { if (text[i] === '\\') i++; i++; } i++; return [s, i]; };
  const value = (path, depth) => {
    if (depth > 500) throw new Error('too deep');
    ws();
    const s = i, c = text[i];
    if (c === '{') {
      i++; ws();
      if (text[i] === '}') i++;
      else while (i < n) {
        ws();
        const [ks, ke] = str();
        const p = [...path, JSON.parse(text.slice(ks, ke))];
        if (!found && offset >= ks && offset < ke) found = p;
        ws(); i++; // ':'
        value(p, depth + 1);
        ws();
        if (text[i++] !== ',') break;
      }
    } else if (c === '[') {
      i++; ws();
      if (text[i] === ']') i++;
      else for (let k = 0; i < n; k++) { value([...path, k], depth + 1); ws(); if (text[i++] !== ',') break; }
    } else if (c === '"') str();
    else { while (i < n && /[-+\w.]/.test(text[i])) i++; if (i === s) throw new Error('bad JSON'); }
    if (!found && offset >= s && offset < i) found = path;
  };
  try { value([], 0); } catch { return null; }
  return found;
}
const jsAccess = (path, root = 'body') => root + path.map((k) => (typeof k === 'number' ? `[${k}]` : /^[A-Za-z_$][\w$]*$/.test(k) ? `.${k}` : `[${JSON.stringify(k)}]`)).join('');
const pathLabel = (path) => (path.length ? jsAccess(path, '').replace(/^\./, '') : 'the body');
const typePhrase = (t) => (t === 'null' ? 'null' : `${/^[aeiou]/.test(t) ? 'an' : 'a'} ${t}`);
const typeName = (v) => (v === null ? 'null' : Array.isArray(v) ? 'list' : typeof v === 'object' ? 'object' : typeof v);

function testCode(kind, path, v) {
  const x = jsAccess(path), label = pathLabel(path);
  const wrap = (title, line) => `pm.test(${JSON.stringify(title)}, () => {\n  const body = pm.response.json();\n  ${line}\n});`;
  const parent = jsAccess(path.slice(0, -1)), last = path[path.length - 1];
  switch (kind) {
    case 'eq': return wrap(`${label} is ${JSON.stringify(v).slice(0, 60)}`, `pm.expect(${x}).to.eql(${JSON.stringify(v)});`);
    case 'exists': return typeof last === 'number'
      ? wrap(`${pathLabel(path.slice(0, -1))} has at least ${last + 1} item${last ? 's' : ''}`, `pm.expect(${parent}.length).to.be.above(${last});`)
      : wrap(`${label} exists`, `pm.expect(${parent}).to.have.property(${JSON.stringify(last)});`);
    case 'type': {
      const t = typeName(v);
      const line = t === 'null' ? `pm.expect(${x}).to.eql(null);` : t === 'list' ? `pm.expect(Array.isArray(${x})).to.be.true;`
        : t === 'object' ? `pm.expect(${x} !== null && typeof ${x} === "object" && !Array.isArray(${x})).to.be.true;` : `pm.expect(typeof ${x}).to.eql(${JSON.stringify(t)});`;
      return wrap(`${label} is ${typePhrase(t)}`, line);
    }
    case 'nonempty': return wrap(`${label} is not empty`, `pm.expect(${x}.length).to.be.above(0);`);
    default: return '';
  }
}

function addToTests(t, code, what) {
  t.ed.test = (t.ed.test.trim() ? t.ed.test.replace(/\s*$/, '\n\n') : '') + code + '\n';
  t.scriptKind = 'test'; // show where it went
  if (cur() === t) { renderScripts(); renderCounts(); markDirty(); }
  toast(`${what} to Scripts → Tests. It runs on the next send.`);
}

function jsonValueMenu(cm, path, anchor) {
  const t = cur();
  let v;
  try { v = path.reduce((o, k) => o[k], JSON.parse(cm.getValue())); } catch { return; }
  const label = pathLabel(path);
  const shown = JSON.stringify(v);
  const items = [];
  if (shown.length <= 200) items.push({ label: `Test: ${label} is ${shown.length > 40 ? shown.slice(0, 40) + '…' : shown}`, onClick: () => addToTests(t, testCode('eq', path, v), 'Test added') });
  if (path.length) items.push({ label: `Test: ${label} exists`, onClick: () => addToTests(t, testCode('exists', path, v), 'Test added') });
  items.push({ label: `Test: ${label} is ${typePhrase(typeName(v))}`, onClick: () => addToTests(t, testCode('type', path, v), 'Test added') });
  if (Array.isArray(v) || typeof v === 'string') items.push({ label: `Test: ${label} is not empty`, onClick: () => addToTests(t, testCode('nonempty', path, v), 'Test added') });
  items.push('-');
  items.push({ label: 'Save to a variable…', onClick: async () => {
    const guess = String([...path].reverse().find((k) => typeof k === 'string') || 'value').replace(/[^\w-]/g, '_');
    const scope = state.activeEnv ? ['environment', `the "${state.envs[state.activeEnv].name}" environment`] : t.cid ? ['collectionVariables', 'the collection'] : ['globals', 'globals'];
    const name = await ask({ title: 'Save to a variable', message: `After each response, the Tests script stores ${label} in ${scope[1]}, so other requests can use it as {{name}}.`, input: { label: 'Variable name', value: guess }, ok: 'Add' });
    if (!name) return;
    const x = jsAccess(path, 'pm.response.json()');
    const expr = v !== null && typeof v === 'object' ? `JSON.stringify(${x})` : x;
    addToTests(t, `// Save ${label} for other requests: {{${name}}}\npm.${scope[0]}.set(${JSON.stringify(name)}, ${expr});`, 'Variable saving added');
  } });
  items.push({ label: 'Copy path', onClick: () => navigator.clipboard.writeText(jsAccess(path, 'pm.response.json()')).then(() => toast('Copied'), () => toast('Copying was blocked by the browser.', 'err')) });
  showMenu(anchor, items);
}

/** Right-click / menu key on the read-only JSON viewer opens jsonValueMenu at that value. */
function attachJsonActions(cm) {
  const at = (x, y) => {
    let a = $('#ctxAnchor');
    if (!a) { a = h('span', { id: 'ctxAnchor', 'aria-label': 'Response value', class: 'ctx-anchor' }); document.body.append(a); }
    a.style.left = `${x}px`; a.style.top = `${y}px`;
    a.focus = () => cm.focus(); // closing the menu returns focus to the viewer
    return a;
  };
  const open = (pos, x, y) => {
    // A click in the indent, after the end of a line or on ":" / "," means that line's key or value.
    const text = cm.getLine(pos.line) || '';
    let ch = Math.min(pos.ch, text.trimEnd().length - 1);
    if (ch < 0) return false;
    if (/\s/.test(text[ch])) { const k = text.slice(ch).search(/\S/); ch = k < 0 ? ch : ch + k; }
    while (ch > 0 && /[,:\s]/.test(text[ch])) ch--;
    pos = { line: pos.line, ch };
    const path = jsonPathAt(cm.getValue(), cm.indexFromPos(pos));
    if (!path) return false;
    cm.setCursor(pos);
    jsonValueMenu(cm, path, at(x, y));
    return true;
  };
  const wrapper = cm.getWrapperElement();
  wrapper.addEventListener('contextmenu', (e) => {
    if (e.target.closest('.CodeMirror-gutters')) return;
    if (open(cm.coordsChar({ left: e.clientX, top: e.clientY }, 'window'), e.clientX, e.clientY)) e.preventDefault();
  });
  wrapper.addEventListener('keydown', (e) => {
    if (!(e.key === 'ContextMenu' || (e.shiftKey && e.key === 'F10'))) return;
    const c = cm.cursorCoords(null, 'window');
    if (open(cm.getCursor(), c.left, c.bottom)) { e.preventDefault(); e.stopPropagation(); }
  }, true);
}
