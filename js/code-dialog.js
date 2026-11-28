// The Generate code dialog.
import { h } from './dom.js';
import { toast, ui } from './ui.js';
import { GLOBALS_ID, backend, ls, scopesFor, state } from './state.js';
import { holdDynamicValues, merged, resolve } from './vars.js';
import { effectiveAuth } from './execute.js';
import { buildWire, requestSnapshot } from './wire.js';
import { cur } from './tabs.js';
import { CM_MODES, codeEditor } from './editor.js';
import { openDialog } from './dialog.js';
import { GENERATORS, SECRET_HEADER } from './codegen.js';

function codeWire(mask) {
  const t = cur();
  const sc = scopesFor(t.cid);
  const ai = effectiveAuth(t.ed, t.cid, t.itemId);
  if (ai.auth.type === 'oauth2') ai.auth = { ...ai.auth, _token: { accessToken: '<access-token>' } }; // the real one is fetched when sending
  const built = buildWire(t.ed, requestSnapshot(t.ed), merged(sc), ai);
  if (built.error) return built;
  const w = built.wire;
  try { // the URL as the server sends it: spaces and non-ASCII encoded, user:password@ turned into Basic auth
    const u = new URL(w.url);
    if (u.username || u.password) {
      const user = decodeURIComponent(u.username), pw = decodeURIComponent(u.password);
      u.username = ''; u.password = '';
      if (!w.headers.some(([k]) => /^authorization$/i.test(k))) w.headers.push(['Authorization', `Basic ${btoa(unescape(encodeURIComponent(`${user}:${pw}`)))}`]);
    }
    u.hash = '';
    w.url = u.href;
  } catch { /* buildWire checked it */ }
  if (w.method === 'HEAD' || (w.method === 'GET' && backend.mode !== 'local')) { // what send() does with these bodies
    if (w.body.kind !== 'none') w.headers = w.headers.filter(([k]) => k.toLowerCase() !== 'content-type');
    w.body = { kind: 'none' };
  }
  if (mask) {
    const a = effectiveAuth(t.ed, t.cid, t.itemId).auth;
    const vars = merged(sc);
    const apiKeyHeader = a.type === 'apikey' && a.in !== 'query' ? resolve(a.key, vars).toLowerCase() : '';
    w.headers = w.headers.map(([k, v]) => [k, SECRET_HEADER.test(k) || k.toLowerCase() === apiKeyHeader
      ? (/^authorization$/i.test(k) ? v.replace(/^(\w+\s+).+$/, '$1••••••') : '••••••') : v]);
    // values of Secret variables (and auth secrets) are hidden wherever they were substituted
    const secrets = new Set();
    const addSecret = (v) => { if (v && String(v).length >= 3) secrets.add(String(v)); };
    for (const doc of [state.envs[state.activeEnv], state.envs[GLOBALS_ID]]) for (const v of (doc && doc.values) || []) if (v.type === 'secret') addSecret(v.value);
    for (const v of (t.cid && state.cols[t.cid] && state.cols[t.cid].variable) || []) if (v.type === 'secret') addSecret(v.value);
    if (a.type === 'bearer') addSecret(resolve(a.token, vars));
    if (a.type === 'basic') addSecret(resolve(a.password, vars));
    if (a.type === 'apikey') addSecret(resolve(a.value, vars));
    for (const sec of [...secrets]) { secrets.add(encodeURIComponent(sec)); secrets.add(new URLSearchParams({ x: sec }).toString().slice(2)); }
    const hide = (str) => [...secrets].sort((x, y) => y.length - x.length).reduce((acc, sec) => acc.split(sec).join('••••••'), String(str));
    w.url = hide(w.url);
    w.headers = w.headers.map(([k, v]) => [k, hide(v)]);
    if (w.body.kind === 'text') w.body = { ...w.body, text: hide(w.body.text) };
    if (w.body.kind === 'formdata') w.body = { ...w.body, fields: w.body.fields.map((f) => (f.file ? f : { ...f, value: hide(f.value) })) };
    if (a.type === 'apikey' && a.in === 'query') { try { const u = new URL(w.url); u.searchParams.set(resolve(a.key, merged(sc)), '••••••'); w.url = u.toString(); } catch { /* keep */ } }
  }
  return { wire: w };
}

export function openCode() {
  const t = cur();
  if (!t) return;
  let lang = ls.get('apiman:codeLang', 'curl');
  const maskCheck = ui.check({ label: 'Hide secrets', help: 'Masks tokens, API keys and cookies, so the code is safe to paste into chats and tickets.', checked: true, cls: 'dlg-after' });
  const mask = maskCheck.input;
  const LANG_MODE = { curl: 'shell', httpie: 'shell', fetch: 'javascript', python: 'python', java: 'java', go: 'go', powershell: 'powershell' };
  const viewer = codeEditor({ readOnly: true, label: 'Generated code', cls: 'codegen' });
  const pre = { set textContent(v) { if (viewer.cm) { viewer.cm.setValue(v); viewer.cm.setOption('mode', CM_MODES[LANG_MODE[lang]] ?? null); } else viewer.querySelector('pre').textContent = v; },
                get textContent() { return viewer.cm ? viewer.cm.getValue() : viewer.querySelector('pre').textContent; } };
  const tabsBar = h('div', { class: 'seg dlg-tabs', role: 'radiogroup', 'aria-label': 'Language' });
  const draw = () => {
    ui.seg(['curl', 'httpie', 'powershell', 'fetch', 'python', 'java', 'go'].filter((k) => GENERATORS[k]).map((k) => [k, GENERATORS[k].label]), lang,
      (k) => { lang = k; ls.set('apiman:codeLang', k); draw(); tabsBar.querySelector('.on')?.focus(); }, { into: tabsBar });
    const r = codeWire(mask.checked);
    pre.textContent = r.error ? `// ${r.error}` : GENERATORS[lang].gen(r.wire, { timeout: state.settings.timeout });
  };
  mask.addEventListener('change', draw);
  holdDynamicValues(true); // {{$guid}} and friends keep one value while the dialog is open
  draw();
  openDialog({
    title: 'Generate code',
    cancel: 'Close',
    onClose: () => { holdDynamicValues(false); },
    focus: '#dlgFoot .btn.primary',
    wide: true,
    body: [tabsBar, viewer, maskCheck],
    buttons: [{ label: 'Copy', primary: true, onClick: async () => { await navigator.clipboard.writeText(pre.textContent); toast('Code copied'); return false; } }],
  });
}
