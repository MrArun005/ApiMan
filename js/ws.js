// WebSocket tabs: connect, send, the live message log.
import { $, MOD, h } from './dom.js';
import { bufToB64, fmtMs, fmtSize } from './util.js';
import { toast, ui } from './ui.js';
import { scopesFor } from './state.js';
import { merged, missingVarMessage, resolve, unresolved } from './vars.js';
import { cur } from './tabs.js';
import { switchPane } from './editor.js';
import { prettyJson, renderResponse } from './response.js';

// ---------- WebSocket ----------
// A ws:// or wss:// URL turns the tab into a WebSocket client: Send becomes Connect, the response pane a live
// message log with a composer. It uses the browser's own WebSocket (so it works in both modes, through your VPN).
export const isWsUrl = (url) => /^\s*wss?:\/\//i.test(String(url || ''));
const WS_LOG_MAX = 2000;

export function wsConnect(t) {
  const vars = merged(scopesFor(t.cid));
  const url = resolve(t.ed.url, vars).trim();
  const missing = unresolved([url]);
  if (missing.length) { toast(missingVarMessage(missing, vars), 'err'); return; }
  try { new URL(url); } catch { toast(`"${url}" isn't a valid URL.`, 'err'); return; }
  const headers = t.ed.headers.filter((x) => !x.disabled && x.key);
  const proto = headers.find((x) => /^sec-websocket-protocol$/i.test(x.key));
  const protocols = proto ? resolve(proto.value, vars).split(',').map((s) => s.trim()).filter(Boolean) : [];
  const ignored = headers.filter((x) => x !== proto).map((x) => x.key);
  const ws = { url, log: [], state: 'connecting', opened: 0 };
  t.ws = ws;
  const add = (dir, data, extra = {}) => {
    ws.log.push({ dir, data, at: Date.now(), ...extra });
    if (ws.log.length > WS_LOG_MAX) ws.log.splice(0, ws.log.length - WS_LOG_MAX);
    if (cur() === t) renderWsLog(t, dir === 'in' || dir === 'out');
  };
  if (ignored.length) add('info', `Browsers can't send custom headers on a WebSocket, so ${ignored.join(', ')} ${ignored.length > 1 ? 'were' : 'was'} not sent. Put tokens in a query parameter, or the Sec-WebSocket-Protocol header (sent as the subprotocol).`);
  let sock;
  try { sock = protocols.length ? new WebSocket(url, protocols) : new WebSocket(url); } catch (e) { ws.state = 'closed'; add('err', e.message); renderResponse(); return; }
  sock.binaryType = 'arraybuffer';
  ws.sock = sock;
  add('info', `Connecting to ${url}${protocols.length ? ` (subprotocol ${protocols.join(', ')})` : ''}…`);
  sock.onopen = () => { ws.state = 'open'; ws.opened = Date.now(); add('info', `Connected${sock.protocol ? `, subprotocol ${sock.protocol}` : ''}.`); if (cur() === t) renderResponse(); };
  sock.onmessage = (e) => {
    if (typeof e.data === 'string') add('in', e.data);
    else add('in', `(binary, ${fmtSize(e.data.byteLength)}) ${bufToB64(new Uint8Array(e.data)).slice(0, 2000)}`, { binary: true });
  };
  sock.onerror = () => add('err', 'Connection error (the browser doesn\'t say more: check the URL, and that the server accepts WebSocket connections from this page).');
  sock.onclose = (e) => {
    ws.state = 'closed';
    add('info', `Disconnected${e.code ? ` (code ${e.code}${e.reason ? `: ${e.reason}` : ''})` : ''}${ws.opened ? ` after ${fmtMs(Date.now() - ws.opened)}` : ''}.`);
    if (cur() === t) renderResponse();
  };
  renderResponse();
}
export function wsDisconnect(t) { if (t.ws && t.ws.sock && t.ws.state !== 'closed') t.ws.sock.close(1000, 'Closed in ApiMan'); }
function wsSend(t, text) {
  const ws = t.ws;
  if (!ws || ws.state !== 'open') { toast('Connect first.', 'warn'); return false; }
  const msg = resolve(text, merged(scopesFor(t.cid)));
  ws.sock.send(msg);
  ws.log.push({ dir: 'out', data: msg, at: Date.now() });
  renderWsLog(t, true);
  return true;
}

export function renderWs(t) {
  const ws = t.ws;
  const status = $('#respStatus');
  const label = { connecting: 'Connecting…', open: 'Connected', closed: 'Disconnected' }[ws.state];
  status.replaceChildren(ui.value(label, ws.state === 'open' ? 'ok' : ws.state === 'closed' ? 'err' : ''),
    h('span', { class: 'm-time' }, `${ws.log.filter((m) => m.dir === 'in').length} in, ${ws.log.filter((m) => m.dir === 'out').length} out`));
  for (const id of ['#cntRHeaders', '#cntRCookies', '#cntRTests', '#cntRDiff', '#cntRConsole']) $(id).textContent = '';
  t.respTab = 'rbody';
  switchPane('#respTabs', 'rbody');
  $('#respTools').hidden = true;
  const send = () => { if (wsSend(t, input.value)) { input.value = ''; t.wsDraft = ''; input.focus(); } };
  const input = ui.textarea({ code: true, short: true, rows: 3, 'aria-label': 'Message to send', placeholder: ws.state === 'open' ? 'Message: {{variables}} work' : 'Connect to send messages', value: t.wsDraft || '',
    onInput: (e) => { t.wsDraft = e.target.value; },
    onkeydown: (e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); e.stopPropagation(); send(); } } });
  // Same building blocks as the rest of the response pane: a .pane-tools row, Console-style lines, small buttons.
  const tools = ui.toolbar([ui.input({ type: 'search', size: 'small', id: 'wsFilter', placeholder: 'Filter messages', 'aria-label': 'Filter messages', value: t.wsFilter || '', onInput: (e) => { t.wsFilter = e.target.value; renderWsLog(t, false); } })],
    [ui.button({ label: 'Clear', variant: 'ghost', size: 'small', onClick: () => { ws.log = []; renderWsLog(t, false); } })]);
  const compose = h('div', { class: 'ws-compose' }, input,
    ui.toolbar([ui.hint(`${MOD}+Enter sends`)], [ui.button({ label: 'Send', size: 'small', disabled: ws.state !== 'open', onClick: send })]));
  $('#respBody').replaceChildren(h('div', { class: 'ws' }, tools, h('div', { class: 'console ws-log', id: 'wsLog', role: 'log', 'aria-live': 'polite' }), compose));
  renderWsLog(t, true);
}
function renderWsLog(t, stick) {
  const box = $('#wsLog');
  if (!box || cur() !== t) return;
  const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  const f = (t.wsFilter || '').toLowerCase();
  const rows = t.ws.log.filter((m) => !f || String(m.data).toLowerCase().includes(f)).slice(-500).map((m) => {
    let body = String(m.data);
    if ((m.dir === 'in' || m.dir === 'out') && /^\s*[[{]/.test(body)) { try { JSON.parse(body); body = prettyJson(body, 2); } catch { /* as sent */ } }
    const time = new Date(m.at).toLocaleTimeString([], { hour12: false }) + '.' + String(m.at % 1000).padStart(3, '0');
    return ui.logLine(`${{ in: '↓', out: '↑', info: '·', err: '!' }[m.dir]} ${time}`, body, m.dir === 'err' ? 'err' : m.dir === 'info' ? 'muted' : '', { title: { in: 'Received', out: 'Sent', info: 'Info', err: 'Error' }[m.dir] });
  });
  box.replaceChildren(...(rows.length ? rows : [ui.hint(f ? 'No messages match.' : 'No messages yet.')]));
  if (stick && atEnd) { box.scrollTop = box.scrollHeight; requestAnimationFrame(() => { box.scrollTop = box.scrollHeight; }); } // follow new messages unless you scrolled up
  const st = $('#respStatus .m-time');
  if (st) st.textContent = `${t.ws.log.filter((m) => m.dir === 'in').length} in, ${t.ws.log.filter((m) => m.dir === 'out').length} out`;
}
