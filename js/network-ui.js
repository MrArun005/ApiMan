// Settings > Network (local mode): client certificates per host, extra trusted CA certificates, and the proxy
// (backend/netconfig.py). Saved on its own button: each certificate is loaded once on save, so a wrong file or
// passphrase is said there and then.
import { h } from './dom.js';
import { toast, ui } from './ui.js';
import { api } from './storage.js';

/** The tab's content: built at once, filled when the stored settings arrive. */
export function networkPane() {
  const certBox = h('div');
  const caIn = ui.input({ code: true, placeholder: '~/certs/company-ca.pem', spellcheck: 'false', autocomplete: 'off', 'aria-label': 'CA certificates file' });
  const proxyUrl = ui.input({ code: true, placeholder: 'http://proxy.example.com:3128', spellcheck: 'false', autocomplete: 'off', 'aria-label': 'Proxy address' });
  const bypassIn = ui.input({ code: true, placeholder: 'localhost, .internal.example.com', spellcheck: 'false', autocomplete: 'off', 'aria-label': 'No proxy for' });
  const proxyFields = h('div', { class: 'grid-2' }, ui.field('Proxy address', proxyUrl, { hint: 'user:password@ before the host if it needs a sign-in.' }),
    ui.field('No proxy for', bypassIn, { hint: 'Host names, .suffixes, or * for none.' }));
  let mode = 'system';
  const modeSeg = h('div', { class: 'seg', role: 'radiogroup', 'aria-label': 'Proxy' });
  const drawMode = () => { ui.seg([['system', 'System'], ['none', 'None'], ['custom', 'Custom']], mode, (v) => { mode = v; proxyFields.hidden = v !== 'custom'; }, { label: 'Proxy', into: modeSeg }); proxyFields.hidden = mode !== 'custom'; };
  let certs = [];
  const row = (c) => {
    const host = ui.input({ code: true, value: c.host || '', placeholder: 'api.example.com', spellcheck: 'false', autocomplete: 'off', 'aria-label': 'Host' });
    const cert = ui.input({ code: true, value: c.cert || '', placeholder: '~/certs/client.pem', spellcheck: 'false', autocomplete: 'off', 'aria-label': 'Certificate file' });
    const key = ui.input({ code: true, value: c.key || '', placeholder: '~/certs/client.key (if not in the certificate)', spellcheck: 'false', autocomplete: 'off', 'aria-label': 'Key file' });
    const pass = ui.input({ type: 'password', value: '', placeholder: c.hasPassphrase ? 'Unchanged (stored)' : 'Passphrase, if the key has one', autocomplete: 'new-password', 'aria-label': 'Key passphrase' });
    const el = h('div', null,
      h('div', { class: 'grid-3' }, ui.field('Host', host), ui.field('Certificate (PEM)', cert), ui.field('Key (PEM)', key)),
      h('div', { class: 'field-row' }, ui.field('Key passphrase', pass, { narrow: true }), ui.button({ label: 'Remove', variant: 'ghost', size: 'small', onClick: () => { certs = certs.filter((x) => x.el !== el); el.remove(); drawEmpty(); } })));
    return { el, read: () => ({ host: host.value.trim(), cert: cert.value.trim(), key: key.value.trim(), ...(pass.value ? { passphrase: pass.value } : {}) }) };
  };
  const empty = ui.hint('None. A certificate is shown only to the host it is for, on every redirect too.');
  const drawEmpty = () => { empty.hidden = certs.length > 0; };
  const add = (c = {}) => { const r = row(c); certs.push(r); certBox.append(r.el); drawEmpty(); };
  const fill = (s) => {
    certs = []; certBox.replaceChildren(empty);
    for (const c of s.certificates || []) add(c);
    drawEmpty();
    caIn.value = s.caFile || '';
    mode = (s.proxy && s.proxy.mode) || 'system';
    proxyUrl.value = (s.proxy && s.proxy.url) || '';
    bypassIn.value = (s.proxy && s.proxy.bypass) || '';
    drawMode();
  };
  const save = async () => {
    try {
      fill(await api('PUT', '/api/settings/network', { certificates: certs.map((r) => r.read()).filter((c) => c.host || c.cert), caFile: caIn.value.trim(), proxy: { mode, url: proxyUrl.value.trim(), bypass: bypassIn.value.trim() } }));
      toast('Network settings saved', 'ok');
    } catch (e) { toast(e.message, 'err'); }
  };
  drawMode();
  api('GET', '/api/settings/network').then(fill).catch((e) => toast(e.message, 'err'));
  return [
    ui.sectionHead('Client certificates', 'mutual TLS, per host', ui.button({ label: 'Add certificate', size: 'small', onClick: () => add() })),
    certBox,
    ui.sectionHead('Trusted CA certificates', 'besides the system\'s', null),
    ui.field('Certificates file (PEM)', caIn, { hint: 'For internal servers signed by your company\'s CA: safer than skipping certificate checks.' }),
    ui.sectionHead('Proxy', null, null),
    modeSeg,
    ui.hint('System uses the HTTP_PROXY, HTTPS_PROXY and NO_PROXY environment variables.'),
    proxyFields,
    ui.actions(ui.button({ label: 'Save network settings', size: 'small', onClick: save })),
    ui.hint('Kept on this computer (in the data folder\'s private .apiman folder, never in git). Requests, the Runner and the command line all use them.'),
  ];
}
