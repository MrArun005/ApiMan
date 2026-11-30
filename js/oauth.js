// OAuth 2.0: authorization code (+PKCE), client credentials, password; tokens kept per session.
import { $, h } from './dom.js';
import { bufToB64, isLocalHost, utf8b64 } from './util.js';
import { toast, ui } from './ui.js';
import { backend, ls } from './state.js';
import { resolve } from './vars.js';
import { anyDialogOpen, closeDialog, linkLabels, openDialog } from './dialog.js';

// =====================================================================================================
// OAuth 2.0: authorization code (+PKCE), client credentials, password. Tokens are fetched and refreshed
// automatically on Send, live only in this browser tab's session, and are never written to collection files.
// =====================================================================================================
const OAUTH_GRANTS = [['authorization_code', 'Authorization code'], ['client_credentials', 'Client credentials'], ['password', 'Password (legacy)']];
const oauthRedirectUri = () => new URL('oauth-callback.html', location.origin + location.pathname).href; // see oauth-callback.html
const b64url = (bytes) => bufToB64(bytes).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
const randomB64url = (n = 32) => b64url(crypto.getRandomValues(new Uint8Array(n)));

function oauthResolved(auth, vars) {
  const r = (s) => resolve(s ?? '', vars).trim();
  return {
    grant: OAUTH_GRANTS.some(([g]) => g === auth.grant) ? auth.grant : 'authorization_code',
    authUrl: r(auth.authUrl), tokenUrl: r(auth.tokenUrl), clientId: r(auth.clientId), clientSecret: r(auth.clientSecret), scope: r(auth.scope),
    audience: r(auth.audience), username: r(auth.username), password: resolve(auth.password ?? '', vars),
    clientAuth: auth.clientAuth === 'body' ? 'body' : 'header', pkce: auth.pkce !== false, headerPrefix: (auth.headerPrefix ?? 'Bearer').trim(),
  };
}
/** Where a token is kept. owner is the collection that got it: a token is never reused by another collection, so an
 *  imported collection that copies your token settings can't put your token on its own requests. */
async function oauthKey(c, owner) {
  const id = JSON.stringify([owner || '', c.grant, c.tokenUrl, c.clientId, c.scope, c.audience, c.grant === 'password' ? c.username : '']);
  return 'apiman:oauth:' + b64url(new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(id)))).slice(0, 24);
}
const oauthMem = new Map();
function oauthLoad(key) {
  if (oauthMem.has(key)) return oauthMem.get(key);
  try { const v = JSON.parse(sessionStorage.getItem(key) || 'null'); if (v) oauthMem.set(key, v); return v; } catch { return null; }
}
function oauthStore(key, tok) {
  if (tok) oauthMem.set(key, tok); else oauthMem.delete(key);
  try { if (tok) sessionStorage.setItem(key, JSON.stringify(tok)); else sessionStorage.removeItem(key); } catch { /* memory only */ }
  window.dispatchEvent(new Event('apiman:oauth')); // open Auth forms refresh their token status
}
const oauthFresh = (tok) => !!tok && !!tok.accessToken && (!tok.expiresAt || tok.expiresAt - Date.now() > 30_000);

async function oauthTokenRequest(c, params) {
  const headers = [['Content-Type', 'application/x-www-form-urlencoded'], ['Accept', 'application/json']];
  const form = new URLSearchParams(params);
  if (c.clientAuth === 'header' && c.clientSecret) headers.push(['Authorization', 'Basic ' + utf8b64(`${encodeURIComponent(c.clientId)}:${encodeURIComponent(c.clientSecret)}`)]);
  else { form.set('client_id', c.clientId); if (c.clientSecret) form.set('client_secret', c.clientSecret); }
  if (c.audience) form.set('audience', c.audience);
  let target;
  try { target = new URL(c.tokenUrl); } catch { throw new Error('Set a valid Token URL in the OAuth 2.0 settings.'); }
  if (target.protocol === 'http:' && !isLocalHost(target.hostname)) throw new Error(`The token URL uses plain HTTP (${target.origin}); OAuth credentials must go over https://.`);
  const res = await backend.send({ method: 'POST', url: target.toString(), headers, body: { kind: 'text', text: form.toString() } });
  if (res.error) throw new Error(`Token request failed: ${res.error}`);
  let data = {};
  try { data = JSON.parse(res.body || '{}'); } catch { data = Object.fromEntries(new URLSearchParams(res.body || '')); } // some providers answer form-encoded
  if (res.status >= 400 || data.error || !data.access_token) {
    const why = data.error ? `${data.error}${data.error_description ? `: ${data.error_description}` : ''}` : `HTTP ${res.status}${res.body ? ` ${String(res.body).slice(0, 200)}` : ''}`;
    throw new Error(`The token endpoint refused: ${why}`);
  }
  const expiresIn = Number(data.expires_in);
  return { accessToken: String(data.access_token), tokenType: String(data.token_type || 'Bearer'), refreshToken: data.refresh_token ? String(data.refresh_token) : '',
    scope: data.scope ? String(data.scope) : c.scope, expiresAt: Number.isFinite(expiresIn) && expiresIn > 0 ? Date.now() + expiresIn * 1000 : 0, obtainedAt: Date.now() };
}

/** Opens the provider's sign-in page in a popup and resolves with the authorization code. */
async function oauthAuthorize(c) {
  let url;
  try { url = new URL(c.authUrl); } catch { throw new Error('Set a valid Auth URL in the OAuth 2.0 settings.'); }
  const st = randomB64url(16);
  const verifier = c.pkce ? randomB64url(48) : '';
  url.searchParams.set('response_type', 'code');
  url.searchParams.set('client_id', c.clientId);
  url.searchParams.set('redirect_uri', oauthRedirectUri());
  if (c.scope) url.searchParams.set('scope', c.scope);
  if (c.audience) url.searchParams.set('audience', c.audience);
  url.searchParams.set('state', st);
  if (verifier) {
    url.searchParams.set('code_challenge', b64url(new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier)))));
    url.searchParams.set('code_challenge_method', 'S256');
  }
  const pending = ls.get('apiman:oauthPending', {});
  for (const [k, v] of Object.entries(pending)) if (Date.now() - v > 15 * 60_000) delete pending[k];
  pending[st] = Date.now();
  ls.set('apiman:oauthPending', pending);
  const shell = window.pywebview && window.pywebview.api; // the desktop app opens a native sign-in window
  localStorage.removeItem('apiman:oauthResult');
  const popup = shell && shell.open_auth ? await shell.open_auth(url.toString()) : window.open(url.toString(), 'apiman-oauth', 'popup,width=520,height=700');
  if (!popup) throw new Error('The sign-in window was blocked. Allow pop-ups for ApiMan and try again.');
  try {
    const msg = await new Promise((resolveMsg, reject) => {
      let bc = null;
      const done = (m) => { if (!m || m.state !== st) return; cleanup(); resolveMsg(m); };
      const onWin = (e) => { if (e.origin === location.origin && e.data && e.data.apimanOAuth) done(e.data.apimanOAuth); };
      const cleanup = () => {
        window.removeEventListener('message', onWin); if (bc) bc.close(); clearTimeout(timer); clearInterval(poll);
        if ($('#dlg').dataset.oauth === st) { delete $('#dlg').dataset.oauth; if ($('#dlg').open) closeDialog(); }
      };
      try { bc = new BroadcastChannel('apiman-oauth'); bc.onmessage = (e) => done(e.data); } catch { /* opener message only */ }
      window.addEventListener('message', onWin);
      // native windows have no opener, and may not share BroadcastChannel: the callback page also leaves it in storage
      const poll = setInterval(() => { const m = ls.get('apiman:oauthResult', null); if (m && m.state === st) { localStorage.removeItem('apiman:oauthResult'); done(m); } }, 400);
      const timer = setTimeout(() => { cleanup(); reject(new Error('Sign-in timed out after 10 minutes.')); }, 10 * 60_000);
      if (anyDialogOpen()) { toast(`Finish signing in to ${url.host} in the window that opened.`, 'muted'); return; } // never replace a dialog with unsaved edits
      openDialog({
        title: 'Sign in',
        body: [h('p', { class: 'hint' }, `Finish signing in to ${url.host} in the window that opened. This dialog closes by itself when you're done.`),
          h('p', { class: 'hint' }, 'If the provider says the redirect URI is wrong, register this one for your client: ', h('code', null, oauthRedirectUri()))],
        buttons: [], cancel: 'Cancel',
        onClose: () => { cleanup(); reject(new Error('Sign-in cancelled.')); },
      });
      $('#dlg').dataset.oauth = st;
    });
    if (msg.error) throw new Error(`Sign-in failed: ${msg.error}${msg.errorDescription ? ` (${msg.errorDescription})` : ''}`);
    return { code: msg.code, verifier };
  } finally {
    const p2 = ls.get('apiman:oauthPending', {}); delete p2[st]; ls.set('apiman:oauthPending', p2);
  }
}

/**
 * A usable access token for this auth config: the cached one, a refreshed one, or a new one.
 * interactive=false (Runner, Diff runs) never opens a sign-in window.
 */
export async function oauthToken(auth, vars, { interactive = true, force = false, owner = '' } = {}) {
  const c = oauthResolved(auth, vars);
  if (!c.tokenUrl) throw new Error('Set the Token URL in the OAuth 2.0 auth settings.');
  if (!c.clientId) throw new Error('Set the Client ID in the OAuth 2.0 auth settings.');
  const key = await oauthKey(c, owner);
  const have = oauthLoad(key);
  if (!force && oauthFresh(have)) return have;
  let tok = null;
  if (!force && have && have.refreshToken) {
    try { tok = await oauthTokenRequest(c, { grant_type: 'refresh_token', refresh_token: have.refreshToken, ...(c.scope ? { scope: c.scope } : {}) }); } catch { tok = null; }
    if (tok && !tok.refreshToken) tok.refreshToken = have.refreshToken; // providers may keep the old one valid
  }
  if (!tok) {
    if (c.grant === 'client_credentials') tok = await oauthTokenRequest(c, { grant_type: 'client_credentials', ...(c.scope ? { scope: c.scope } : {}) });
    else if (c.grant === 'password') tok = await oauthTokenRequest(c, { grant_type: 'password', username: c.username, password: c.password, ...(c.scope ? { scope: c.scope } : {}) });
    else {
      if (!interactive) throw new Error(have ? 'The OAuth 2.0 token expired and couldn\'t be refreshed. Open the request and click "Get new token".' : 'No OAuth 2.0 token yet. Open the request\'s Auth tab and click "Get new token".');
      const { code, verifier } = await oauthAuthorize(c);
      tok = await oauthTokenRequest(c, { grant_type: 'authorization_code', code, redirect_uri: oauthRedirectUri(), ...(verifier ? { code_verifier: verifier } : {}) });
    }
  }
  oauthStore(key, tok);
  return tok;
}
async function oauthClear(auth, vars, owner) { oauthStore(await oauthKey(oauthResolved(auth, vars), owner), null); }
async function oauthPeek(auth, vars, owner) { try { return oauthLoad(await oauthKey(oauthResolved(auth, vars), owner)); } catch { return null; } }

/** The OAuth 2.0 part of the auth form. vars() gives the variables to resolve {{…}} with. */
export function oauthFields(model, field, onChange, vars, owner = () => '') {
  const sel = (label, key, opts, onPick) => ui.field(label, ui.select(opts, { value: model[key] ?? opts[0][0], onChange: (e) => { model[key] = e.target.value; onChange(); if (onPick) onPick(); } }), { narrow: true });
  const box = h('div');
  const status = ui.hint('', { role: 'status', 'aria-live': 'polite' });
  const showStatus = async () => {
    const tok = await oauthPeek(model, vars(), owner());
    if (!tok || !tok.accessToken) { status.textContent = model.grant === 'authorization_code' || !model.grant ? 'No token yet: you\'ll sign in on the first send.' : 'No token yet: one is fetched on the first send.'; return; }
    const left = tok.expiresAt ? Math.round((tok.expiresAt - Date.now()) / 60000) : null;
    status.textContent = !oauthFresh(tok) ? (tok.refreshToken ? 'Token expired: it refreshes on the next send.' : 'Token expired: get a new one.')
      : `Token ready${left == null ? '' : `, expires in ${left < 120 ? `${left} min` : `${Math.round(left / 60)} h`}`}.`;
  };
  const onToken = () => { if (box.isConnected) showStatus(); else window.removeEventListener('apiman:oauth', onToken); };
  window.addEventListener('apiman:oauth', onToken);
  const draw = () => {
    const grant = model.grant || 'authorization_code';
    const kids = [sel('Grant type', 'grant', OAUTH_GRANTS, draw)];
    if (grant === 'authorization_code') kids.push(field('Auth URL', 'authUrl', { placeholder: 'https://login.example.com/oauth2/authorize' }));
    kids.push(field('Token URL', 'tokenUrl', { placeholder: 'https://login.example.com/oauth2/token' }));
    kids.push(h('div', { class: 'grid-2' }, field('Client ID', 'clientId', { placeholder: '{{clientId}}' }), field('Client secret', 'clientSecret', { secret: true, placeholder: grant === 'authorization_code' ? 'Optional with PKCE' : '{{clientSecret}}' })));
    if (grant === 'password') kids.push(h('div', { class: 'grid-2' }, field('Username', 'username'), field('Password', 'password', { secret: true })));
    kids.push(h('div', { class: 'grid-2' }, field('Scope', 'scope', { placeholder: 'openid profile api.read' }), field('Audience', 'audience', { placeholder: 'Optional' })));
    kids.push(h('div', { class: 'grid-2' }, sel('Send client credentials', 'clientAuth', [['header', 'As Basic auth header'], ['body', 'In the request body']]),
      field('Header prefix', 'headerPrefix', { placeholder: 'Bearer' })));
    if (grant === 'authorization_code') {
      kids.push(ui.check({ label: 'Use PKCE', help: 'Recommended. Required for clients without a secret.', checked: model.pkce !== false, onChange: (e) => { model.pkce = e.target.checked; onChange(); } }));
      kids.push(ui.field('Callback URL (register it with your provider)', ui.secretField(ui.input({ value: oauthRedirectUri(), readonly: true, spellcheck: 'false' }),
        ui.iconButton('copy', 'Copy the callback URL', () => navigator.clipboard.writeText(oauthRedirectUri()).then(() => toast('Copied'), () => toast('Copying was blocked by the browser.', 'err'))))));
    }
    kids.push(status, ui.actions(
      ui.button({ label: 'Get new token', size: 'small', onClick: async (e) => {
        const btn = e.currentTarget; btn.disabled = true;
        try { await oauthToken(model, vars(), { force: true, owner: owner() }); toast('Got a new token'); } catch (err) { toast(err.message, 'err'); } finally { btn.disabled = false; showStatus(); }
      } }),
      ui.button({ label: 'Clear token', size: 'small', onClick: async () => { await oauthClear(model, vars(), owner()); showStatus(); toast('Token cleared'); } })));
    kids.push(ui.hint('Tokens stay in this browser tab, never in collection files.'));
    box.replaceChildren(...kids);
    linkLabels(box);
    showStatus();
  };
  draw();
  return box;
}
