// GitHub and GitLab (docs/hosting-api.md): accounts, open a repository (clone), publish this folder, propose changes as
// a pull/merge request, the workspace's open requests, sync and auto-pull. Tokens never reach the page: git's
// credential helper keeps them. Every control comes from ui.* (DESIGN.md).
import { $, h } from './dom.js';
import { toast, ui } from './ui.js';
import { ask, closeDialog, openDialog } from './dialog.js';
import { state } from './state.js';
import { gitApi, gitError, gitState, refreshData, refreshGit } from './git-ui.js';

const HELP = {
  no_helper: 'Git has no credential helper to keep your sign-in safely. Run the command below once in a terminal, then try again.',
  not_signed_in: 'Sign in to this host first.',
  bad_token: 'The host refused the token. Sign in again with a new one.',
  forbidden: 'The token is missing a permission. Create one with the scopes listed in Accounts.',
  rate_limited: 'The host is rate-limiting requests. Try again in a few minutes.',
  network: 'The host can\'t be reached. Check your connection or VPN.',
  unknown_host: 'The remote isn\'t on GitHub, GitLab or a server added in Accounts.',
  no_commits: 'Commit something first, then publish.',
  run_going: 'A run is going. Wait for it to finish.',
  exists: 'That name is taken.',
  auth: 'Sign-in needed, or no access to that repository.',
};
const hostError = (e) => HELP[e.code] || gitError(e);
const TOKEN_HELP = {
  github: 'GitHub → Settings → Developer settings → Personal access tokens. Classic with the "repo" scope, or fine-grained for the repositories you choose with Contents and Pull requests: Read and write.',
  gitlab: 'GitLab → Preferences → Access tokens, with the "api" scope.',
};
const TOKEN_PAGE = { 'https://github.com': 'https://github.com/settings/tokens', 'https://gitlab.com': 'https://gitlab.com/-/user_settings/personal_access_tokens' };

let accounts = null; // GET /api/hosting/accounts
let settings = null; // GET /api/hosting/settings
let autoTimer = null;

async function loadAccounts() {
  try { accounts = await gitApi('GET', '/api/hosting/accounts'); } catch { accounts = null; }
  return accounts;
}
const signedIn = () => ((accounts && accounts.accounts) || []).filter((a) => a.signedIn && a.valid !== false);

/** A git/hosting job: start it, poll /api/git/job until it ends, return the finished job (or throw what stopped it). */
export async function runJob(path, body, label) {
  toast(`${label}…`, 'muted');
  let { job } = await gitApi('POST', path, body);
  while (job && job.running) { await new Promise((r) => setTimeout(r, 450)); ({ job } = await gitApi('GET', '/api/git/job')); }
  if (job && !job.ok) throw Object.assign(new Error(job.error || 'Failed'), job);
  return job;
}

// =====================================================================================================
// Accounts
// =====================================================================================================
export async function openAccounts() {
  await Promise.all([loadAccounts(), gitApi('GET', '/api/hosting/settings').then((s) => { settings = s; }, () => {})]);
  if (!accounts) { toast('This copy of ApiMan has no GitHub/GitLab support on its server.', 'warn'); return; }
  const helper = accounts.helper || {};
  const body = [];
  if (!helper.configured) {
    body.push(ui.note(HELP.no_helper, 'warn'), h('div', { class: 'field-row' }, h('pre', { class: 'code-block' }, helper.fix || ''),
      ui.button({ label: 'Copy', size: 'small', onClick: () => navigator.clipboard.writeText(helper.fix || '').then(() => toast('Copied', 'ok')) })));
  } else if (helper.plaintext) {
    body.push(ui.note('Your git keeps credentials in plain text (~/.git-credentials). A keychain helper is safer.', 'warn'));
  }
  for (const a of accounts.accounts) {
    body.push(h('div', { class: 'section-head' }, h('strong', null, a.name), ui.pill(a.provider === 'github' ? 'GitHub' : 'GitLab'),
      a.signedIn ? (a.valid === false ? ui.pill('sign in again', 'err') : ui.pill(`signed in as ${a.login}`, 'ok')) : ui.pill('not signed in'),
      h('span', { class: 'spacer' }),
      a.signedIn ? ui.button({ label: 'Sign out', variant: 'ghost', size: 'small', onClick: async () => { await gitApi('POST', '/api/hosting/signout', { host: a.host }); toast(`Signed out of ${a.name}`, 'ok'); closeDialog(); openAccounts(); } }) : null,
      ui.button({ label: a.signedIn ? 'Use another token' : 'Sign in', size: 'small', onClick: () => { closeDialog(); signIn(a); } })),
    a.host !== 'https://github.com' && a.host !== 'https://gitlab.com' ? ui.hint(a.host) : null);
  }
  const autoSel = ui.select([[0, 'Off'], [5, 'Every 5 minutes'], [15, 'Every 15 minutes'], [30, 'Every 30 minutes'], [60, 'Every hour']], { value: settings ? settings.autoPullMinutes : 0 });
  body.push(ui.sectionHead('Keep up to date'), ui.field('Pull new commits automatically', autoSel, { hint: 'Fast-forward only: it never merges, never pushes, and skips when you have changes in the way.' }));
  openDialog({ title: 'GitHub and GitLab', wide: true, body,
    buttons: [
      { label: 'Add a self-hosted server…', left: true, onClick: async () => { closeDialog(); addHost(); return false; } },
      { label: 'Save', primary: true, onClick: async () => {
        settings = await gitApi('PUT', '/api/hosting/settings', { autoPullMinutes: Number(autoSel.value) });
        startAutoPull();
        toast('Saved', 'ok');
        return true;
      } },
    ] });
}

async function addHost() {
  const provider = ui.select([['gitlab', 'GitLab (self-hosted)'], ['github', 'GitHub Enterprise Server']], { value: 'gitlab' });
  const base = ui.input({ code: true, placeholder: 'https://git.example.com', spellcheck: 'false' });
  const name = ui.input({ placeholder: 'Company GitLab' });
  openDialog({ title: 'Add a self-hosted server', confirm: true,
    body: [ui.field('Kind', provider), ui.field('Address', base, { hint: 'https:// and the host only (a port is fine): nothing after it.' }), ui.field('Name', name)],
    buttons: [{ label: 'Add', primary: true, onClick: async () => {
      const s = settings || await gitApi('GET', '/api/hosting/settings');
      settings = await gitApi('PUT', '/api/hosting/settings', { hosts: [...(s.hosts || []), { provider: provider.value, base: base.value.trim().replace(/\/+$/, ''), name: name.value.trim() || base.value.trim() }] });
      toast('Server added', 'ok');
      setTimeout(openAccounts, 0);
      return true;
    } }] });
}

/** Sign in to one host: GitHub's device flow when it's set up there, else a personal access token. */
export async function signIn(a) {
  if (a.deviceFlow) {
    let d;
    try { d = await gitApi('POST', '/api/hosting/device/start', { host: a.host }); } catch (e) { if (e.code !== 'no_client_id') { toast(hostError(e), 'err'); return false; } }
    if (d) return deviceFlow(a, d);
  }
  return new Promise((resolve) => {
    const token = ui.input({ type: 'password', code: true, placeholder: a.provider === 'github' ? 'ghp_… or github_pat_…' : 'glpat-…', autocomplete: 'off', spellcheck: 'false' });
    openDialog({ title: `Sign in to ${a.name}`, confirm: true, onClose: () => resolve(false),
      body: [ui.hint(TOKEN_HELP[a.provider]), ui.field('Personal access token', token, { hint: 'Kept by git\'s credential helper (your keychain), the same place git in a terminal uses. ApiMan never stores it.' })],
      buttons: [
        ...(TOKEN_PAGE[a.host] ? [{ label: 'Create a token', left: true, onClick: () => { window.open(TOKEN_PAGE[a.host], '_blank', 'noopener'); return false; } }] : []),
        { label: 'Sign in', primary: true, onClick: async () => {
          try {
            const r = await gitApi('POST', '/api/hosting/token', { host: a.host, token: token.value.trim() });
            toast(`Signed in to ${a.name} as ${r.login}`, 'ok');
            if (r.ok === false && r.missing && r.missing.length) toast(`The token is missing: ${r.missing.join(', ')}. Some actions won't work.`, 'warn');
            await loadAccounts(); resolve(true); return true;
          } catch (e) { toast(hostError(e), 'err'); if (e.code === 'no_helper') { resolve(false); setTimeout(openAccounts, 0); return true; } return false; }
        } },
      ] });
  });
}

function deviceFlow(a, d) {
  return new Promise((resolve) => {
    let stopped = false, wait = (d.interval || 5) * 1000;
    const status = ui.hint('Waiting for you to enter the code on GitHub…');
    openDialog({ title: `Sign in to ${a.name}`, confirm: true, onClose: () => { stopped = true; resolve(false); },
      body: [ui.hint('Enter this code on GitHub:'), h('pre', { class: 'code-block' }, d.userCode), status],
      buttons: [
        { label: 'Copy code', left: true, onClick: () => { navigator.clipboard.writeText(d.userCode).then(() => toast('Copied', 'ok')); return false; } },
        { label: 'Open GitHub', primary: true, onClick: () => { window.open(d.verificationUri, '_blank', 'noopener'); return false; } },
      ] });
    window.open(d.verificationUri, '_blank', 'noopener');
    const tick = async () => {
      if (stopped) return;
      try {
        const r = await gitApi('POST', '/api/hosting/device/poll', { id: d.id });
        if (r.state === 'pending') { if (r.interval) wait = r.interval * 1000; setTimeout(tick, wait); return; }
        stopped = true;
        if (r.state === 'done') { toast(`Signed in to ${a.name} as ${r.login}`, 'ok'); await loadAccounts(); closeDialog(); resolve(true); return; }
        status.textContent = r.error || 'Sign-in didn\'t finish. Start again.';
      } catch (e) { stopped = true; status.textContent = hostError(e); }
    };
    setTimeout(tick, wait);
  });
}

/** Make sure some account is signed in; offer to sign in to one if none is. Resolves to the signed-in accounts. */
async function needAccount() {
  await loadAccounts();
  if (!accounts) { toast('This copy of ApiMan has no GitHub/GitLab support on its server.', 'warn'); return []; }
  if (signedIn().length) return signedIn();
  await openAccounts();
  return [];
}

// =====================================================================================================
// Open a repository: list, search, clone, switch to it
// =====================================================================================================
export async function openRepo() {
  const accts = await needAccount();
  if (!accts.length) return;
  let host = accts[0].host, page = 1, q = '', chosen = null;
  const list = h('div', { class: 'chg-list', role: 'listbox', 'aria-label': 'Repositories' });
  const search = ui.input({ type: 'search', placeholder: 'Filter by name', 'aria-label': 'Filter repositories' });
  const more = ui.button({ label: 'More', variant: 'ghost', size: 'small', onClick: () => { page += 1; load(true); } });
  const parent = ui.input({ code: true, value: (state.dataDir || '').replace(/[\\/][^\\/]+[\\/]?$/, '') || '', spellcheck: 'false' });
  const name = ui.input({ spellcheck: 'false' });
  const shallow = ui.check({ label: 'Only the latest commit (faster, short history)' });
  const load = async (append = false) => {
    if (!append) { page = 1; list.replaceChildren(ui.hint('Loading…')); }
    try {
      const r = await gitApi('GET', `/api/hosting/repos?host=${encodeURIComponent(host)}&page=${page}&perPage=30${q ? `&q=${encodeURIComponent(q)}` : ''}`);
      if (!append) list.replaceChildren();
      for (const repo of r.repos) {
        if (!repo.cloneUrl) continue;
        list.append(h('div', { class: 'chg-row', role: 'option', tabindex: '0', title: repo.description || repo.fullName,
          onclick: (e) => { chosen = repo; name.value = repo.name; [...list.children].forEach((c) => c.classList.toggle('on', c === e.currentTarget)); },
          onkeydown: (e) => { if (e.key === 'Enter') e.currentTarget.click(); } },
          h('span', { class: 'chg-name' }, h('span', null, repo.fullName), repo.description ? h('span', { class: 'chg-path' }, repo.description) : null),
          repo.private ? ui.pill('private') : null));
      }
      if (!list.children.length) list.append(ui.empty(h('p', null, q ? `No repository matches "${q}".` : 'No repositories.')));
      more.hidden = !r.hasMore;
    } catch (e) { list.replaceChildren(ui.note(hostError(e), 'err')); more.hidden = true; }
  };
  let t;
  search.addEventListener('input', () => { clearTimeout(t); t = setTimeout(() => { q = search.value.trim(); load(); }, 300); });
  openDialog({ title: 'Open a repository', wide: true, tall: true,
    body: [
      accts.length > 1 ? ui.field('Account', ui.seg(accts.map((a) => [a.host, `${a.name} · ${a.login}`]), host, (k) => { host = k; load(); }, { label: 'Account' })) : ui.hint(`${accts[0].name} · signed in as ${accts[0].login}`),
      search, list, more,
      h('div', { class: 'grid-2' }, ui.field('Clone into folder', parent, { hint: 'An existing folder; the repository goes in a new folder inside it.' }), ui.field('Folder name', name)),
      shallow,
      ui.hint('When the clone is done it becomes your data folder. Your current folder stays as it is.'),
    ],
    buttons: [{ label: 'Clone and open', primary: true, onClick: async () => {
      if (!chosen) { toast('Pick a repository first.', 'warn'); return false; }
      if (!parent.value.trim()) { toast('Choose the folder to clone into.', 'warn'); return false; }
      try {
        const job = await runJob('/api/git/clone', { url: chosen.cloneUrl, parent: parent.value.trim(), name: name.value.trim() || chosen.name, shallow: shallow.input.checked, switch: true }, `Cloning ${chosen.fullName}`);
        const r = job.result || {};
        if (r.switched === false) { toast(`Cloned to ${r.path}, but not opened: ${r.switchError || 'a run is going'}.`, 'warn'); return true; }
        toast(`Opened ${chosen.fullName}`, 'ok');
        setTimeout(() => location.reload(), 600); // a new data folder: start fresh on it
        return true;
      } catch (e) { toast(hostError(e), 'err'); return false; }
    } }] });
  load();
}

// =====================================================================================================
// Publish this folder, propose changes, open requests, sync
// =====================================================================================================
export async function publishFolder() {
  const accts = await needAccount();
  if (!accts.length) return;
  const host = ui.select(accts.map((a) => [a.host, `${a.name} · ${a.login}`]), { value: accts[0].host });
  const name = ui.input({ value: (state.dataDir || '').split(/[\\/]/).filter(Boolean).pop() || 'apis', spellcheck: 'false' });
  const desc = ui.input({ placeholder: 'API collections and tests' });
  const priv = ui.check({ label: 'Private', checked: true });
  openDialog({ title: 'Publish this folder', confirm: true,
    body: [ui.hint('Creates a repository, adds it as origin and pushes your commits. Commit first: only committed work is published.'),
      ui.field('Where', host), ui.field('Repository name', name), ui.field('Description', desc), priv],
    buttons: [{ label: 'Publish', primary: true, onClick: async () => {
      try {
        const job = await runJob('/api/hosting/publish', { host: host.value, name: name.value.trim(), private: priv.input.checked, description: desc.value.trim() }, 'Publishing');
        toast(`Published to ${job.result.repo && job.result.repo.webUrl ? job.result.repo.webUrl : host.value}`, 'ok');
        await refreshGit();
        return true;
      } catch (e) { toast(e.failedStep ? `Stopped at "${e.failedStep}": ${hostError(e)}` : hostError(e), 'err'); return false; }
    } }] });
}

/** Branch, commit the ticked files, push, and open a pull/merge request: one step for the person. */
export async function proposeChanges() {
  const paths = [...gitState.sel];
  if (!paths.length) { toast('Tick the files to propose first.', 'warn'); return; }
  await loadAccounts();
  const login = (signedIn()[0] || {}).login || 'me';
  const message = (gitState.draft || '').trim();
  const slug = (message || 'changes').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 40) || 'changes';
  const branch = ui.input({ code: true, value: `${login}/${slug}`, spellcheck: 'false' });
  const title = ui.input({ value: message || '' });
  const msg = ui.input({ value: message || '' });
  const body = ui.textarea({ prose: true, placeholder: 'What changed and why (Markdown)' });
  const base = ui.input({ placeholder: 'the default branch', spellcheck: 'false' });
  openDialog({ title: 'Propose changes', wide: true,
    body: [ui.hint(`${paths.length} file${paths.length > 1 ? 's' : ''}: ${paths.join(', ')}`),
      h('div', { class: 'grid-2' }, ui.field('New branch', branch), ui.field('Into', base)),
      ui.field('Commit message', msg), ui.field('Title', title), ui.field('Description', body)],
    buttons: [{ label: 'Propose', primary: true, onClick: async () => {
      if (!msg.value.trim() || !title.value.trim()) { toast('A commit message and a title are needed.', 'warn'); return false; }
      try {
        const job = await runJob('/api/hosting/propose', { branch: branch.value.trim(), message: msg.value.trim(), paths, title: title.value.trim(), body: body.value, ...(base.value.trim() ? { base: base.value.trim() } : {}) }, 'Proposing');
        const r = job.result || {};
        gitState.sel.clear(); gitState.draft = '';
        await refreshGit();
        toast(`Opened #${r.number} into ${r.base}`, 'ok');
        if (r.url) window.open(r.url, '_blank', 'noopener');
        return true;
      } catch (e) {
        const where = e.failedStep ? ` (stopped at "${e.failedStep}"; done: ${(e.completed || []).join(', ') || 'nothing'})` : '';
        toast(`${hostError(e)}${where}`, 'err');
        await refreshGit();
        return false;
      }
    } }] });
}

/** Changes' right column when no file is picked: the workspace's open pull/merge requests. */
export async function pullsPanel(root) {
  const box = h('section', { class: 'chg-history' }, ui.sectionHead('Open requests', 'loading…'));
  root.append(box);
  let r;
  try { r = await gitApi('GET', '/api/hosting/pulls'); } catch (e) {
    if (['not_signed_in', 'bad_token'].includes(e.code)) box.replaceChildren(ui.sectionHead('Open requests'), ui.hint('Sign in to see this repository\'s pull/merge requests.'), ui.actions(ui.button({ label: 'Sign in', size: 'small', onClick: openAccounts })));
    else box.remove(); // no remote on a known host, or no hosting support: nothing to show
    return;
  }
  box.replaceChildren(ui.sectionHead('Open requests', `${r.project} · ${r.pulls.length}`),
    ...(r.pulls.length ? r.pulls.map((p) => h('div', { class: 'chg-commit-row' },
      ui.pill(`#${p.number}`, p.draft ? '' : 'ok'),
      h('span', { class: 'chg-subject', title: p.title }, p.title),
      h('span', { class: 'hint' }, `${p.author} · ${p.branch || 'unknown branch'}${p.fork ? ' · fork' : ''}`),
      p.branch ? ui.button({ label: 'Check out', variant: 'ghost', size: 'small', onClick: () => checkoutPull(p) }) : null,
      p.url ? ui.button({ label: 'Open', variant: 'ghost', size: 'small', onClick: () => window.open(p.url, '_blank', 'noopener') }) : null))
      : [ui.hint('No open requests.')]));
}

async function checkoutPull(p) {
  if (!await ask({ title: `Check out #${p.number}?`, message: `Switches to ${p.branch}${p.fork ? ' (read-only: it lives in someone else\'s copy)' : ''}. Your uncommitted changes stay, unless they'd be overwritten (then nothing changes).`, ok: 'Check out' })) return;
  try {
    const job = await runJob('/api/hosting/pulls/checkout', { number: p.number }, `Checking out #${p.number}`);
    const r = job.result || {};
    toast(`On ${r.branch}${r.note ? `: ${r.note}` : ''}`, r.readOnly ? 'warn' : 'ok');
  } catch (e) { toast(e.code === 'would_overwrite' ? `${hostError(e)} ${(e.files || []).join(', ')}` : hostError(e), 'err'); }
  await refreshData(); await refreshGit();
}

/** Fetch, merge if behind, push if ahead: one button. Conflicts hand over to the Changes conflict screens. */
export async function syncNow() {
  try {
    const job = await runJob('/api/git/sync', {}, 'Syncing');
    const r = job.result || {};
    if (r.conflicts && r.conflicts.length) toast(`Merged with ${r.conflicts.length} conflict${r.conflicts.length > 1 ? 's' : ''}: settle them, then sync again`, 'warn');
    else toast(r.pushed ? `Synced: pushed to ${r.upstream}` : r.merged ? 'Synced: pulled the latest' : 'Already in sync', 'ok');
  } catch (e) { toast(hostError(e), 'err'); }
  await refreshData(); await refreshGit();
}

/** Auto-pull (settings.autoPullMinutes): the page drives it, fast-forward only, quiet unless something's in the way. */
export function startAutoPull() {
  clearInterval(autoTimer); autoTimer = null;
  const mins = settings && settings.autoPullMinutes;
  if (!mins) return;
  autoTimer = setInterval(async () => {
    if (document.visibilityState !== 'visible' || gitState.busy || !(gitState.status && gitState.status.upstream)) return;
    try {
      let { job } = await gitApi('POST', '/api/git/sync', { auto: true });
      while (job && job.running) { await new Promise((r) => setTimeout(r, 600)); ({ job } = await gitApi('GET', '/api/git/job')); }
      const r = (job && job.result) || {};
      if (r.skipped === 'would_overwrite' || r.skipped === 'diverged') { if (!startAutoPull.told) { startAutoPull.told = true; toast('New commits on the remote: sync when you\'re ready.', 'muted'); } }
      else if (r.merged) { await refreshData(); await refreshGit(); }
    } catch { /* busy, a run going, offline: try again next time */ }
  }, mins * 60 * 1000);
}

export async function initHosting() {
  try { settings = await gitApi('GET', '/api/hosting/settings'); } catch { return; } // no hosting support on this server
  startAutoPull();
  if (document.documentElement.dataset.section === 'changes') refreshGit();
}

/** The server has GitHub/GitLab support (Changes offers sync, publish, propose and requests). */
export function hostingAvailable() { return !!settings; }
