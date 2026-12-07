/* ApiMan: the Changes (git) and Monitors screens, on /api/git and /api/monitors (docs/git-api.md, docs/monitors-api.md).
   An ES module; every control comes from ui.* (DESIGN.md). */

import { backend, state } from './state.js';
import { plural } from './folder.js';
import { API_TOKEN } from './storage.js';
import { $, $$, h } from './dom.js';
import { toast, ui } from './ui.js';
import { diffJson, lineDiff } from './diff.js';
import { cx } from './util.js';
import { renderLineDiff } from './diff-view.js';
import { anyDialogOpen, ask, openDialog } from './dialog.js';
import { refreshCollections, refreshEnvironments } from './data.js';
import { renderEnvPicker } from './doc-dialogs.js';
import { renderAll } from './editor.js';
import { fitTabs, showMenu } from './menus.js';
import { eachRequest } from './model.js';
import { labelWithFolder } from './sidebar.js';
import { hostingAvailable, openAccounts, proposeChanges, publishFolder, pullsPanel, syncNow } from './hosting-ui.js';

export const gitState = { info: null, status: null, sel: new Set(), focus: null, view: 'field', busy: false, timer: null };
const monState = { list: null, editing: null, token: {}, runs: {}, form: null };

const isLocal = () => !!(backend && backend.mode === 'local');
const KIND_LETTER = { modified: 'M', added: 'A', deleted: 'D', renamed: 'R', typechange: 'T', untracked: 'A', conflicted: 'U' };
const KIND_TONE = { modified: 'warn', added: 'ok', untracked: 'ok', deleted: 'err', renamed: 'warn', typechange: 'warn', conflicted: 'err' };
const GIT_HELP = {
  auth: 'Sign-in needed or no access. ApiMan uses the same credentials as git in a terminal: your system\'s credential helper or keychain, or your SSH key. Set them up once, then try again.',
  network: 'The remote can\'t be reached. Check your connection or VPN.',
  timeout: 'Git took too long and was stopped.',
  rejected: 'The remote has commits you don\'t have yet. Pull first, then push.',
  no_upstream: 'This branch isn\'t on the remote yet. Push it first.',
  detached: 'You\'re not on a branch. Switch to one first.',
  would_overwrite: 'Your changes to these files would be overwritten. Commit or discard them first.',
  nothing_to_commit: 'Nothing to commit in the files you chose.',
  busy: 'Another git operation is running. Try again in a moment.',
  no_remote: 'This repository has no remote. Add one in a terminal (git remote add origin <url>), then push.',
};
export const gitError = (e) => (e.code === 'in_progress' ? e.message : GIT_HELP[e.code]) || e.message; // the server names the merge, rebase, cherry-pick or revert

/** api() with the git error's code and extra fields kept (the page shows them). */
export async function gitApi(method, path, body) {
  const r = await fetch(path, { method, headers: { ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}), ...(API_TOKEN ? { 'X-ApiMan-Token': API_TOKEN } : {}) },
    body: body !== undefined ? JSON.stringify(body) : undefined });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(data.error || r.statusText), data, { status: r.status });
  return data;
}

// =====================================================================================================
// Sections: the rail switches between Requests, Changes and Monitors
// =====================================================================================================
export function setSection(name) {
  if (name !== 'requests' && !isLocal()) name = 'requests'; // git and monitors need the local server
  const root = document.documentElement;
  if ((root.dataset.section || 'requests') === name && name !== 'requests') { renderSection(); return; }
  root.dataset.section = name;
  $$('.rail-btn[data-section]').forEach((b) => {
    const on = b.dataset.section === name;
    b.classList.toggle('on', on);
    if (on) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
  });
  $('#sectionView').hidden = name === 'requests' || name === 'automation'; // Changes, Monitors, Mock servers, Docs
  $('#automationView').hidden = name !== 'automation'; // kept when hidden: a run going on keeps going
  renderSection();
}
function renderSection() {
  const name = document.documentElement.dataset.section || 'requests';
  if (name === 'changes') renderChanges();
  if (name === 'monitors') renderMonitors();
  if (name === 'automation' && sectionHooks.automation) sectionHooks.automation($('#automationView'));
  if ((name === 'mocks' || name === 'docs') && sectionHooks[name]) sectionHooks[name]($('#sectionView'));
}
/** Sections built elsewhere (Automation: automation.js), registered at start so this module needn't import them. */
export const sectionHooks = {};
/** Opening a request from anywhere brings the Requests section back. */
export function showRequests() { if ((document.documentElement.dataset.section || 'requests') !== 'requests') setSection('requests'); }

// =====================================================================================================
// Git: detect, status, the rail badge, the status bar and the header's branch
// =====================================================================================================
export async function refreshGit({ render = true, onlyIfChanged = false } = {}) {
  if (!isLocal()) return;
  try {
    gitState.info = await gitApi('GET', '/api/git');
    gitState.status = gitState.info.repo ? await gitApi('GET', '/api/git/status') : null;
  } catch { gitState.info = null; gitState.status = null; } // an older server without /api/git: no Changes section
  const files = (gitState.status && gitState.status.files) || [];
  const live = new Set(files.map((f) => f.path));
  for (const p of [...gitState.sel]) if (!live.has(p)) gitState.sel.delete(p);
  if (gitState.focus && !live.has(gitState.focus)) gitState.focus = null;
  const badge = $('#railChanges .rail-badge');
  if (badge) badge.hidden = !files.length;
  $('#railChanges').hidden = !gitState.info || gitState.info.installed === false;
  const info = gitState.info, st = gitState.status;
  const bar = $('#gitStatus');
  if (bar) {
    bar.hidden = !(info && info.repo);
    if (info && info.repo) {
      const ab = st && st.upstream ? ` ↑${st.ahead || 0} ↓${st.behind || 0}` : '';
      $('#gitStatusText').textContent = `${st && st.branch ? st.branch : 'detached'}${ab}${files.length ? ` · ${files.length} change${files.length > 1 ? 's' : ''}` : ''}`;
    }
  }
  $('#workspaceBranch').textContent = info && info.repo && st && st.branch ? `/ ${st.branch}` : '';
  // the 5-second refresh redraws Changes only when git's answer changed: a redraw reloads the open file's diff, its history
  // and the pull requests, and closes anything you expanded
  const sig = JSON.stringify([info, st]);
  if (onlyIfChanged && sig === gitState.sig) return;
  gitState.sig = sig;
  if (render && document.documentElement.dataset.section === 'changes') renderChanges();
}

// =====================================================================================================
// Changes screen
// =====================================================================================================
export function renderChanges() {
  const view = $('#sectionView');
  const info = gitState.info;
  if (!info) { view.replaceChildren(ui.emptyPane({ icon: 'info', title: 'Git isn\'t available here', text: 'This copy of ApiMan has no git support on its server.' })); return; }
  if (info.installed === false || info.tooOld) {
    view.replaceChildren(ui.emptyPane({ icon: 'alert', title: info.tooOld ? `Git ${info.version} is too old` : 'Git isn\'t installed', text: info.help || 'Install git, then reopen ApiMan.' }));
    return;
  }
  if (!info.repo || info.dataIgnored) { // ignored by the repository around it: nothing in it can be committed there
    view.replaceChildren(ui.emptyPane({
      icon: 'folder', title: info.dataIgnored ? 'Your data folder is ignored by its repository' : 'Your data folder isn\'t a git repository yet',
      text: info.error || (info.dataIgnored ? `The repository at ${info.root} ignores this folder, so nothing in it can be committed there. Make the data folder a repository of its own.` : null) || 'Make it one to see what changed, commit it and share it through GitHub or GitLab. Nothing is committed until you say so.',
      actions: info.code ? [] : [ui.button({ label: 'Make it a repository', onClick: () => gitInit() })],
    }));
    return;
  }
  const st = gitState.status || { files: [] };
  const files = st.files || [];
  const conflicted = files.filter((f) => f.kind === 'conflicted');
  if ((!gitState.focus || !files.some((f) => f.path === gitState.focus)) && st.state !== 'merge') gitState.focus = files.length ? files[0].path : null; // never an empty pane while there are changes

  // left: the changed files, the branch, sync, and the commit box
  const branchBtn = ui.button({ label: st.branch || 'detached', icon: 'branch', variant: 'ghost', size: 'small', 'aria-haspopup': 'menu', title: 'Branches', onClick: (e) => branchMenu(e.currentTarget) });
  const hasRemote = !!(st.upstream || (info.remotes && info.remotes.length));
  const sync = [
    hostingAvailable() && hasRemote ? ui.button({ label: 'Sync', size: 'small', title: 'Fetch, merge if behind, push if ahead', onClick: () => syncNow() }) : null,
    ui.button({ label: 'Pull', variant: 'ghost', size: 'small', title: 'Fetch and merge the remote branch', onClick: () => gitJob('pull') }),
    ui.button({ label: st.ahead ? `Push ${st.ahead}` : 'Push', variant: 'ghost', size: 'small', onClick: () => gitJob('push') }),
    ui.iconButton('download', 'Fetch: see what\'s new on the remote', () => gitJob('fetch'), { size: 'small' }),
  ];
  const rows = files.map((f) => ui.fileRow({
    checked: gitState.sel.has(f.path), on: gitState.focus === f.path, letter: KIND_LETTER[f.kind] || '?', tone: KIND_TONE[f.kind] || '',
    label: fileLabel(f), sub: f.from ? `from ${f.from}` : f.path, title: `${f.kind}: ${f.path}`,
    onCheck: (on) => { if (on) gitState.sel.add(f.path); else gitState.sel.delete(f.path); renderChanges(); },
    onClick: () => { gitState.focus = f.path; renderChanges(); },
  }));
  const allOn = files.length && files.every((f) => gitState.sel.has(f.path));
  const secretWarn = [...gitState.sel].filter(looksSecretFile);
  const msg = ui.textarea({ short: true, id: 'commitMsg', placeholder: 'What changed, in a few words', 'aria-label': 'Commit message', value: gitState.draft || '',
    onInput: (e) => { gitState.draft = e.target.value; commitBtn.disabled = !canCommit(); } });
  msg.value = gitState.draft || '';
  const canCommit = () => gitState.sel.size > 0 && !!(gitState.draft || '').trim();
  // the page's one primary: grey until there is something ticked and a message to commit it with
  const commitBtn = ui.button({ label: `Commit ${gitState.sel.size ? plural(gitState.sel.size, 'file') : ''}`.trim(), variant: 'primary', cls: 'grow', disabled: !canCommit() || null, onClick: () => gitCommit() });
  const left = h('aside', { class: 'chg-side' },
    h('div', { class: 'section-head' }, h('span', { class: 'label' }, 'Changes'), ui.count(String(files.length)), h('span', { class: 'spacer' }), branchBtn,
      hostingAvailable() ? ui.iconButton('dots', 'GitHub and GitLab accounts', () => openAccounts(), { size: 'small' }) : null),
    // one line about the remote: sync with it, or (without one) the one thing to do about that
    hasRemote ? h('div', { class: 'actions' }, ...sync, st.upstream ? ui.hint(`${st.upstream} · ↑${st.ahead || 0} ↓${st.behind || 0}`) : null)
      : hostingAvailable() ? h('div', { class: 'field-row' }, ui.hint('Only on this computer so far.'), ui.button({ label: 'Publish…', size: 'small', title: 'Put this folder on GitHub or GitLab', onClick: () => publishFolder() }))
        : ui.hint('No remote: commits stay on this computer.'),
    info.prefix ? ui.note(`Your data folder is ${info.prefix} inside a bigger repository: branches, pull and merge affect the whole repository.`, 'warn') : null,
    files.length ? ui.check({ label: allOn ? 'All selected' : 'Select all', checked: !!allOn, onChange: (e) => { files.forEach((f) => (e.target.checked ? gitState.sel.add(f.path) : gitState.sel.delete(f.path))); renderChanges(); } }) : null,
    h('div', { class: 'chg-list', role: 'list', 'aria-label': 'Changed files' }, ...(rows.length ? rows : [ui.empty(h('p', null, 'No changes. Everything in the data folder is committed.'))])),
    secretWarn.length ? ui.note(`${secretWarn.join(', ')} ${secretWarn.length > 1 ? 'hold' : 'holds'} a value that looks like a secret. Mark it Secret in the environment, or keep the file out of git.`, 'warn') : null,
    st.state === 'merge' ? null : h('div', { class: 'chg-commit' },
      ui.field('Commit message', msg),
      ui.actions(
        commitBtn,
        hasRemote ? ui.button({ label: 'Commit and push', variant: 'ghost', onClick: () => gitCommit({ push: true }) }) : null,
        hostingAvailable() && hasRemote ? ui.button({ label: 'Propose changes…', variant: 'ghost', title: 'A new branch, a commit, a push and a pull/merge request, in one step', onClick: () => proposeChanges() }) : null),
      ui.hint('Only ticked files are committed. Hooks in the repository run as usual.')));

  // right: a merge in progress, or the selected file's changes and history
  const right = h('section', { class: 'chg-main' });
  if (st.state === 'merge') right.append(...mergePanel(conflicted));
  if (gitState.focus) { // open requests follow the file's changes: they are never hidden by a file being open
    const shown = renderFileDetail(right, files.find((f) => f.path === gitState.focus));
    if (st.state !== 'merge' && hostingAvailable() && hasRemote) Promise.resolve(shown).then(() => pullsPanel(right), () => {});
  }
  else if (st.state !== 'merge') {
    right.append(ui.emptyPane({ icon: 'compare', title: files.length ? 'No file selected' : 'Nothing to commit', text: files.length ? 'Pick a file to see its changes.' : 'Everything in this folder is committed.' }));
    if (hostingAvailable() && hasRemote) pullsPanel(right);
  }
  view.replaceChildren(h('div', { class: 'changes' }, left, right));
}

/** A collection or environment file shows its name; anything else its path. */
function fileLabel(f) {
  const col = state.colList.find((c) => f.path === c.id || f.path.endsWith(`/${c.id}`));
  if (col) return col.name;
  const env = state.envList.find((e) => f.path === e.id || f.path.endsWith(`/${e.id}`) || f.path.endsWith(`environments/${e.id}`));
  if (env) return `${env.name} (environment)`;
  return f.path.split('/').pop();
}
/** An environment file with a non-empty value whose name looks like a credential and isn't marked secret. */
function looksSecretFile(path) {
  if (/\.secret\./i.test(path)) return true;
  const env = state.envList.find((e) => path === e.id || path.endsWith(`/${e.id}`));
  const doc = env && state.envs[env.id];
  return !!(doc && (doc.values || []).some((v) => v.enabled !== false && v.value && v.type !== 'secret' && /(token|secret|password|passwd|api[-_]?key|auth|session|cookie)/i.test(v.key || '')));
}

async function renderFileDetail(root, f) {
  if (!f) return;
  const merging = !!(gitState.status && gitState.status.state);
  // in a merge, discarding would leave the incoming change out of it
  const discard = f.kind === 'conflicted' || merging ? null : ui.button({ label: 'Discard changes', variant: 'ghost danger', size: 'small', onClick: () => gitDiscard([f.path]) });
  const head = h('div', { class: 'section-head' }, h('strong', null, fileLabel(f)), ui.state(f.kind[0].toUpperCase() + f.kind.slice(1), KIND_TONE[f.kind] === 'ok' ? 'muted' : KIND_TONE[f.kind] || 'muted'), ui.path(f.path),
    /\.json$/i.test(f.path) ? ui.seg([['field', 'By field'], ['lines', 'Lines']], gitState.view, (k) => { gitState.view = k; renderChanges(); }, { label: 'Diff view' }) : null, discard); // a field view only where there are fields
  const body = h('div', { class: 'chg-diff' }, ui.hint('Loading…'));
  const hist = h('div', { class: 'chg-history' });
  root.append(head, body, hist);
  try {
    const d = await gitApi('GET', `/api/git/file?path=${encodeURIComponent(f.path)}${f.from ? `&from=${encodeURIComponent(f.from)}` : ''}`);
    if (d.conflict) { body.replaceChildren(...conflictSides(f, d)); return; }
    body.replaceChildren(...diffView(d.head, d.work));
  } catch (e) { body.replaceChildren(ui.note(gitError(e), 'err')); }
  try {
    const log = await gitApi('GET', `/api/git/log?path=${encodeURIComponent(f.from || f.path)}&limit=20`);
    hist.replaceChildren(ui.sectionHead('History of this file', log.commits.length ? `${log.commits.length} commit${log.commits.length > 1 ? 's' : ''}` : 'never committed'),
      ...log.commits.map((c, i) => h('div', { class: 'chg-commit-row' }, ui.dot({ tone: i ? 'muted' : 'ok' }), h('span', { class: 'chg-subject' }, c.subject),
        h('span', { class: 'hint' }, `${c.author} · ${relTime(c.date)}`),
        merging ? null : ui.button({ label: 'Restore', variant: 'ghost', size: 'small', title: 'Put this version back as a change you can review', onClick: () => gitRestore(c, f) }))));
  } catch { hist.replaceChildren(); }
}
const relTime = (iso) => { const s = (Date.now() - new Date(iso).getTime()) / 1000; return s < 90 ? 'just now' : s < 5400 ? `${Math.round(s / 60)} min ago` : s < 129600 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} days ago`; };

/** Before → after: field by field for JSON (request names in the paths), else lines. */
function diffView(a, b) {
  const text = (x) => (x == null ? '' : x.text);
  if ((a && a.binary) || (b && b.binary)) return [ui.note('A binary file: no text to compare.', 'warn')];
  if ((a && a.tooLarge) || (b && b.tooLarge)) return [ui.note('Too large to compare here (over 1 MB).', 'warn')];
  const A = text(a).replace(/\r\n/g, '\n'), B = text(b).replace(/\r\n/g, '\n');
  if (gitState.view === 'field') {
    let ja, jb, ok = true;
    try { ja = a ? JSON.parse(A) : {}; jb = b ? JSON.parse(B) : {}; } catch { ok = false; }
    if (ok) {
      const { changes } = diffJson(ja, jb);
      if (!changes.length) return [ui.hint('No field changed (only formatting or order).')];
      // item[3] / item[id="x"] -> the request or folder's name, walking the document the change is in
      const pretty = (p, doc) => {
        let node = doc, out = [], rest = p;
        const re = /^\.?item\[(?:(\d+)|id=("(?:[^"\\]|\\.)*"))\]/;
        for (let m = rest.match(re); m && node && Array.isArray(node.item); m = rest.match(re)) {
          const it = m[1] != null ? node.item[+m[1]] : node.item.find((x) => String(x.id) === JSON.parse(m[2]));
          if (!it) break;
          out.push(it.name || 'Untitled'); node = it; rest = rest.slice(m[0].length);
        }
        rest = rest.replace(/^\./, '');
        return out.length ? `${out.join(' › ')}${rest ? ` · ${rest}` : ''}` : p;
      };
      // a value as it reads best: a string as it is, anything else as indented JSON; a long one is cut to a few lines until asked for
      const show = (v) => JSON.stringify(v, null, 2); // a string keeps its quotes: "5" and 5, "" and null must not look alike
      const cell = (v, kind, note) => {
        if (v === undefined && !note) return h('td', { class: 'muted' }, '–');
        const text = note || show(v), val = h('div', { class: 'diff-val' }, text);
        const more = text.split('\n').length > 4 || text.length > 320 ? ui.button({ label: 'Show all', variant: 'ghost', size: 'small', onClick: (e) => { const on = val.classList.toggle('open'); e.currentTarget.querySelector('.lbl, span')?.replaceChildren(on ? 'Show less' : 'Show all'); if (!e.currentTarget.querySelector('.lbl, span')) e.currentTarget.textContent = on ? 'Show less' : 'Show all'; } }) : null;
        return h('td', { class: cx('mono', kind) }, val, more);
      };
      const WORD = { added: ['Added', 'muted'], removed: ['Removed', 'err'], changed: ['Changed', 'muted'] };
      // one group per request (or folder, or the collection itself): its changed fields under its name, instead of a badge on every row
      const groups = new Map();
      for (const c of changes) {
        const full = pretty(c.path, c.type === 'removed' ? ja : jb) || '(file)';
        const cut = full.lastIndexOf(' · '), where = cut === -1 ? (full.includes(' › ') || full !== c.path ? full : 'Collection') : full.slice(0, cut), field = cut === -1 ? (where === full ? '' : full) : full.slice(cut + 3);
        if (!groups.has(where)) groups.set(where, []);
        groups.get(where).push({ c, field: field || (where === 'Collection' ? full : '(the whole item)') });
      }
      return [...groups].map(([where, list]) => h('div', { class: 'diff-group' },
        ui.sectionHead(where, plural(list.length, 'change')),
        h('table', { class: 'grid boxed' },
          h('thead', null, h('tr', null, h('th', null, 'Field'), h('th', { class: 'tight' }, ''), h('th', null, 'Before'), h('th', null, 'After'))),
          h('tbody', null, ...list.map(({ c, field }) => h('tr', null,
            h('td', { class: 'mono' }, field), h('td', { class: 'tight' }, ui.state(...WORD[c.type])),
            cell(c.before, c.before !== undefined ? 'del' : '', c.note), cell(c.after, c.after !== undefined ? 'ins' : '')))))));
    }
  }
  return [renderLineDiff(lineDiff(A, B), 'Last commit', 'Now')];
}

function conflictSides(f, d) {
  const side = (s) => (s == null ? '(deleted)' : s.text == null ? '(binary)' : s.text);
  return [ui.note('Both you and the remote changed this file. Keep one side whole, or edit it in its own editor and come back.', 'warn'),
    h('div', { class: 'grid-2' },
      h('div', { class: 'field' }, h('span', { class: 'label' }, 'Mine'), h('pre', { class: 'code-block' }, side(d.conflict.ours).slice(0, 4000))),
      h('div', { class: 'field' }, h('span', { class: 'label' }, 'Theirs (the remote)'), h('pre', { class: 'code-block' }, side(d.conflict.theirs).slice(0, 4000)))),
    ui.actions(
      ui.button({ label: 'Keep mine', onClick: () => gitResolve(f.path, 'ours') }),
      ui.button({ label: 'Keep theirs', onClick: () => gitResolve(f.path, 'theirs') }))];
}
function mergePanel(conflicted) {
  return [ui.note(conflicted.length ? `Merging: ${conflicted.length} file${conflicted.length > 1 ? 's' : ''} changed on both sides. Settle each one, then finish the merge.` : 'Every conflict is settled. Finish the merge to commit it.', conflicted.length ? 'warn' : ''),
    ui.actions(
      ui.button({ label: 'Finish merge', onClick: () => gitStep('POST', '/api/git/merge/continue', {}, 'Merge committed') }),
      ui.button({ label: 'Abort merge', variant: 'danger', onClick: async () => { if (await ask({ title: 'Abort the merge?', message: 'Everything goes back to exactly how it was before the pull.', ok: 'Abort merge', danger: true })) gitStep('POST', '/api/git/merge/abort', {}, 'Merge aborted'); } }))];
}

async function gitStep(method, path, body, done) {
  try { await gitApi(method, path, body); if (done) toast(done, 'ok'); } catch (e) { toast(gitError(e), 'err'); }
  await refreshGit();
}
async function gitInit() { await gitStep('POST', '/api/git/init', {}, 'Your data folder is now a git repository'); }
async function gitResolve(path, take) { await gitStep('POST', '/api/git/resolve', { path, take }, `Kept ${take === 'ours' ? 'yours' : 'theirs'}: ${path}`); }
async function gitRestore(c, f) {
  const edited = (gitState.status?.files || []).some((x) => x.path === f.path); // uncommitted edits would be replaced
  if (!await ask(edited
    ? { title: 'Replace your uncommitted changes?', message: `${f.path} has changes that aren't committed. Restoring "${c.subject}" replaces them, and they can't be got back. Commit them first to keep them.`, ok: 'Replace them', danger: true }
    : { title: 'Restore this version?', message: `"${c.subject}" goes back into ${f.path} as a change you can review and commit, or discard. History isn't rewritten.`, ok: 'Restore' })) return;
  await gitStep('POST', '/api/git/restore', { commit: c.commit, path: f.path, ...(c.path && c.path !== f.path ? { from: c.path } : {}), ...(edited ? { confirm: true } : {}) }, 'Restored as a change');
  await refreshData();
}
async function gitDiscard(paths) {
  if (!await ask({ title: `Discard changes to ${paths.length > 1 ? `${paths.length} files` : paths[0]}?`, message: 'They go back to the last commit. A file that was never committed is deleted. This can\'t be undone.', ok: 'Discard', danger: true })) return;
  await gitStep('POST', '/api/git/discard', { paths, confirm: true }, 'Discarded');
  await refreshData();
}
/** Files changed on disk (pull, restore, discard): reload the collections and environments the app shows. */
export async function refreshData() { try { await Promise.all([refreshCollections(), refreshEnvironments()]); renderEnvPicker(); renderAll(); } catch { /* the folder watcher catches up */ } }

async function gitCommit({ push = false } = {}) {
  const paths = [...gitState.sel];
  const message = (gitState.draft || '').trim();
  if (!paths.length) { toast('Tick the files to commit first.', 'warn'); return; }
  if (!message) { toast('Write a commit message first.', 'warn'); $('#commitMsg')?.focus(); return; }
  try {
    const r = await gitApi('POST', '/api/git/commit', { paths, message });
    toast(`Committed ${r.commit.slice(0, 7)}: ${r.subject}`, 'ok');
    gitState.draft = ''; gitState.sel.clear();
    await refreshGit();
    if (push) await gitJob('push');
  } catch (e) {
    if (e.code === 'identity') { if (await askIdentity()) return gitCommit({ push }); return; }
    if (e.code === 'commit_failed') { openDialog({ title: 'The commit was refused', body: [ui.hint('A hook or git said:'), h('pre', { class: 'code-block' }, e.output || e.message)] }); return; }
    toast(gitError(e), 'err');
  }
}
function askIdentity() {
  return new Promise((resolve) => {
    const name = ui.input({ placeholder: 'Ann Smith', autocomplete: 'name' }), email = ui.input({ type: 'email', placeholder: 'ann@example.com', autocomplete: 'email' });
    openDialog({ title: 'Who are you, for git?', confirm: true,
      body: [ui.hint('Commits carry a name and an email. They\'re saved in this repository only (git config --local).'), ui.field('Name', name), ui.field('Email', email)],
      buttons: [{ label: 'Save', primary: true, onClick: async () => { await gitApi('POST', '/api/git/identity', { name: name.value.trim(), email: email.value.trim() }); resolve(true); return true; } }],
      onClose: () => resolve(false) });
  });
}

/** fetch / pull / push run as a background job on the server: start it, then poll until it ends. */
async function gitJob(op) {
  if (gitState.busy) return;
  gitState.busy = true;
  toast(`${op[0].toUpperCase()}${op.slice(1)}ing…`, 'muted');
  try {
    let { job } = await gitApi('POST', `/api/git/${op}`, {});
    while (job && job.running) { await new Promise((r) => setTimeout(r, 400)); ({ job } = await gitApi('GET', '/api/git/job')); }
    if (!job) return;
    if (!job.ok) { toast(job.code === 'would_overwrite' ? `${GIT_HELP.would_overwrite} ${(job.files || []).join(', ')}` : GIT_HELP[job.code] || job.error || 'Git failed', 'err'); return; }
    const r = job.result || {};
    if (op === 'pull') {
      if (r.conflictsOutside && r.conflictsOutside.length) toast(`Pulled, but ${r.conflictsOutside.length} file${r.conflictsOutside.length > 1 ? 's' : ''} outside the data folder ${r.conflictsOutside.length > 1 ? 'are' : 'is'} in conflict: resolve ${r.conflictsOutside.length > 1 ? 'them' : 'it'} in a terminal, or abort the merge in Changes`, 'warn');
      else toast(r.conflicts && r.conflicts.length ? `Pulled with ${r.conflicts.length} conflict${r.conflicts.length > 1 ? 's' : ''}: settle them in Changes` : r.upToDate ? 'Already up to date' : 'Pulled the latest changes', r.conflicts && r.conflicts.length ? 'warn' : 'ok');
      await refreshData();
    } else if (op === 'push') toast(`Pushed to ${r.upstream || r.remote}`, 'ok');
    else toast(r.behind ? `${r.behind} new commit${r.behind > 1 ? 's' : ''} on ${r.upstream}: pull to get them` : 'Nothing new on the remote', 'ok');
  } catch (e) { toast(gitError(e), 'err'); } finally { gitState.busy = false; await refreshGit(); }
}

async function branchMenu(anchor) {
  let b;
  try { b = await gitApi('GET', '/api/git/branches'); } catch (e) { toast(gitError(e), 'err'); return; }
  const sw = (name) => gitStep('POST', '/api/git/switch', { branch: name }, `On ${name.replace(/^[^/]+\//, '')}`).then(refreshData);
  showMenu(anchor, [
    ...b.local.map((x) => ({ label: `${x.name}${x.gone ? ' (gone on the remote)' : ''}`, current: x.current, onClick: () => { if (!x.current) sw(x.name); } })),
    ...(b.remote.filter((r) => !b.local.some((l) => l.upstream === r.name)).length ? ['-'] : []),
    ...b.remote.filter((r) => !b.local.some((l) => l.upstream === r.name)).map((r) => ({ label: `${r.name} (remote)`, onClick: () => sw(r.name) })),
    '-',
    { label: 'New branch…', onClick: async () => {
      const name = await ask({ title: 'New branch', message: 'Starts from where you are now, and switches to it. Your changes come along.', input: { label: 'Name', placeholder: 'feature/refunds' }, ok: 'Create' });
      if (name) await gitStep('POST', '/api/git/branches', { name, switch: true }, `On ${name}`);
    } },
  ]);
}

// =====================================================================================================
// Monitors screen
// =====================================================================================================
const SCHEDULES = [['every-15-minutes', 'Every 15 minutes'], ['hourly', 'Every hour'], ['daily', 'Every day'], ['weekdays', 'On weekdays'], ['weekly', 'Every week'], ['none', 'Only on pull requests'], ['custom', 'Custom (a cron line)']];

async function renderMonitors() {
  const view = $('#sectionView');
  try { monState.list = await gitApi('GET', '/api/monitors'); } catch (e) { view.replaceChildren(ui.emptyPane({ icon: 'alert', title: 'Monitors aren\'t available', text: e.status === 404 ? 'This copy of ApiMan has no monitors support on its server.' : e.message })); return; }
  const L = monState.list;
  const create = () => { monState.editing = {}; renderMonitors(); };
  const cards = L.repoRoot ? L.monitors.map((m) => monitorCard(m)) : [];
  const remote = L.remote ? `${L.remote.host}/${L.remote.repo}` : 'no remote yet';
  const list = h('section', { class: 'mon-list' },
    ui.pageHead({ title: 'Monitors', sub: cards.length ? `Scheduled runs in CI · ${remote}` : 'A collection run on a schedule or on every pull request, in your own GitHub Actions or GitLab CI',
      actions: cards.length ? [ui.button({ label: 'New monitor', icon: 'plus', onClick: create })] : [] }), // with none yet, the steps below offer it
    cards.length ? h('div', { class: 'cards' }, ...cards) : monitorSetup(L, create));
  view.replaceChildren(h('div', { class: cx('monitors', monState.editing && 'editing') }, list, monState.editing ? monitorForm(monState.editing) : null));
}

/** No monitor yet: the steps to the first one, what is already done ticked, and each step's own button when it is the next. */
function monitorSetup(L, create) {
  const n = state.colList.length, repo = !!L.repoRoot;
  const btn = (label, onClick) => ui.button({ label, size: 'small', variant: 'primary', onClick });
  const steps = [
    { done: n > 0, text: 'A collection to run', sub: n ? `${plural(n, 'collection')} in this folder.` : 'Create or import a collection first.' },
    { done: repo, text: 'The folder is in git', sub: repo ? 'Its history is in Changes.' : (L.message || 'Start git for this folder in Changes.'), act: () => btn('Open Changes', () => setSection('changes')) },
    { done: false, text: 'Create the monitor', sub: 'Pick a collection, an environment and when it runs. ApiMan writes the CI file.', act: () => btn('New monitor', create) },
    { done: !!L.remote, text: 'The folder is on GitHub or GitLab', sub: L.remote ? `${L.remote.host}/${L.remote.repo}` : 'CI runs there, so the folder needs a remote. Publish it from Changes.' },
    { done: false, text: 'Commit and push the CI file', sub: 'In Changes. Runs then show on this page.' },
  ];
  const next = steps.findIndex((x) => !x.done);
  // the current step carries its button; a later step shows none until it is the current one
  const tl = ui.steps(steps.map((x, i) => ui.tlStep({ mark: x.done ? 'ok' : i === next ? 'now' : 'todo', text: x.text, sub: x.sub, tone: x.done || i === next ? '' : 'muted', action: x.act && i === next ? x.act() : null })));
  return ui.panel({ title: 'Set up your first monitor', sub: `${steps.filter((x) => x.done).length} of ${steps.length}`, body: tl,
    foot: 'Runs in your own CI. Tokens come from the repository\'s secrets, never from the file ApiMan writes.' });
}

function monitorCard(m) {
  const runs = monState.runs[m.id];
  const last = runs && runs.runs && runs.runs[0];
  const tone = last ? (last.status === 'passed' ? 'ok' : last.status === 'failed' ? 'err' : '') : '';
  const when = m.schedule ? `cron ${m.schedule}${m.provider === 'github' ? ' UTC' : ''}` : '';
  const facts = [when, m.onPullRequest ? 'pull requests' : '', m.environment ? `env ${m.environment.replace(/\.json$/, '')}` : '', m.folder ? `folder ${m.folder}` : ''].filter(Boolean).join(' · ');
  return ui.card({
    title: m.name, tone,
    badge: ui.pill(m.provider === 'github' ? 'GitHub Actions' : 'GitLab CI'),
    dot: last ? ui.dot({ tone, label: last.status }) : null,
    body: [
      ui.hint(`${m.collection.replace(/\.json$/, '')}${facts ? ` · ${facts}` : ''}`),
      m.modified ? ui.note('The file was edited by hand: saving here replaces those edits.', 'warn') : null,
      runs && runs.error ? ui.note(runs.error, 'err') : null,
      runs && runs.runs ? (runs.runs.length
        ? h('div', null, ui.dots(runs.runs.slice(0, 12).reverse().map((r) => ({ tone: r.status === 'passed' ? 'ok' : r.status === 'failed' ? 'err' : 'muted', label: `${r.status} · ${r.branch || ''}` })), { label: 'Recent runs, oldest to newest' }),
          ui.meta([`Last: `, ui.value(last.status, tone), ` · ${last.event} · ${last.started ? relTime(new Date(last.started * 1000).toISOString()) : ''}`]))
        : ui.hint('No runs yet. Commit and push the workflow, then it runs on its schedule.')) : null,
      ui.path(m.path),
    ],
    actions: [
      ui.button({ label: runs ? 'Refresh runs' : 'Show runs', size: 'small', onClick: () => loadRuns(m) }),
      last ? ui.button({ label: 'Open last run', variant: 'ghost', size: 'small', onClick: () => window.open(last.url, '_blank', 'noopener') }) : null,
      ui.button({ label: 'Edit', variant: 'ghost', size: 'small', onClick: () => { monState.editing = m; renderMonitors(); } }),
      ui.button({ label: 'Delete', variant: 'danger', size: 'small', onClick: () => deleteMonitor(m) }),
    ],
  });
}

async function loadRuns(m) {
  let token = monState.token[m.provider];
  if (!token) {
    token = await ask({ title: `${m.provider === 'github' ? 'GitHub' : 'GitLab'} token`, message: m.provider === 'github'
      ? 'A token that can read Actions (fine-grained: Actions read; classic: repo for private repositories). It stays in this window until you close ApiMan, and is never saved.'
      : 'A token with read_api. It stays in this window until you close ApiMan, and is never saved.', input: { label: 'Token', placeholder: m.provider === 'github' ? 'github_pat_…' : 'glpat-…' }, ok: 'Show runs' });
    if (!token) return;
    monState.token[m.provider] = token;
  }
  const [provider, slug] = m.id.split('/');
  try { monState.runs[m.id] = await gitApi('POST', `/api/monitors/${provider}/${slug}/runs`, { token, limit: 12 }); }
  catch (e) { if (e.status === 401) delete monState.token[m.provider]; monState.runs[m.id] = { error: e.message }; }
  renderMonitors();
}

async function deleteMonitor(m) {
  if (!await ask({ title: `Delete the monitor "${m.name}"?`, message: `ApiMan deletes ${m.path}. Commit the deletion in Changes to stop it in CI.`, ok: 'Delete', danger: true })) return;
  const [provider, slug] = m.id.split('/');
  try { const r = await gitApi('DELETE', `/api/monitors/${provider}/${slug}`); afterWrite(r, 'Monitor deleted'); } catch (e) { toast(e.message, 'err'); }
}

/** The New / Edit panel: the form, the secrets this run needs, the workflow file it writes. */
function monitorForm(m) {
  const f = monState.form && monState.form.for === m ? monState.form : (monState.form = {
    for: m, name: m.name || '', provider: m.provider || 'github', collection: m.collection || (state.colList[0] && state.colList[0].id) || '',
    environment: m.environment || '', folder: m.folder || '', iterationData: m.iterationData || '',
    schedule: m.schedule ? (SCHEDULES.some(([k]) => k === m.schedule) ? m.schedule : 'custom') : m.id ? 'none' : 'weekdays', cron: m.schedule || '',
    onPullRequest: m.onPullRequest ?? true, notify: m.notify || '', secrets: m.secrets ? Object.keys(m.secrets) : null, wizard: null, preview: null,
  });
  const body = () => ({
    name: f.name.trim(), provider: f.provider, collection: f.collection, ...(f.environment ? { environment: f.environment } : {}),
    ...(f.folder ? { folder: f.folder } : {}), ...(f.iterationData ? { iterationData: f.iterationData } : {}),
    ...(f.schedule === 'none' ? {} : { schedule: f.schedule === 'custom' ? f.cron.trim() : f.schedule }), onPullRequest: !!f.onPullRequest,
    ...(f.secrets ? { secrets: f.secrets } : {}), ...(f.notify.trim() ? { notify: { webhookSecretName: f.notify.trim() } } : {}),
    ...(m.id ? { replace: true } : {}),
  });
  const col = state.cols[f.collection];
  const folders = [];
  if (col) eachRequest(col.item || [], () => {}, [], (fs) => fs.forEach((x) => folders.push(x.name)));
  const panel = h('aside', { class: 'mon-form', 'aria-label': m.id ? `Edit ${m.name}` : 'New monitor' });
  const draw = () => {
    const secretsBox = h('div', { class: 'mon-secrets' }, ui.sectionHead('Secrets this run needs', 'passed to the run as --var'));
    if (f.wizard && f.wizard.error) secretsBox.append(ui.note(f.wizard.error, 'err'));
    else if (f.wizard) {
      const vars = f.wizard.variables.filter((v) => v.supported);
      if (!f.secrets) f.secrets = vars.filter((v) => v.ciSecret).map((v) => v.name);
      secretsBox.append(vars.length ? h('div', { class: 'chg-list' }, ...vars.map((v) => ui.check({
        label: h('span', null, h('span', { class: 'mono' }, v.name), ' → ', h('span', { class: 'mono' }, v.secretName)),
        help: [v.source ? `value from ${v.source}` : 'Not saved in any environment: add it as a CI secret.', v.committedValue ? ' · a secret value is committed: move it to a CI secret' : ''].join(''),
        checked: f.secrets.includes(v.name), onChange: (e) => { f.secrets = e.target.checked ? [...new Set([...f.secrets, v.name])] : f.secrets.filter((x) => x !== v.name); },
      }))) : ui.hint('No variables: nothing to pass from CI.'));
    } else secretsBox.append(ui.hint('Checking which variables the collection uses…'));
    panel.replaceChildren(...[
      h('div', { class: 'section-head' }, h('strong', null, m.id ? `Edit ${m.name}` : 'New monitor'), h('span', { class: 'spacer' }),
        ui.iconButton('x', 'Close', () => { monState.editing = null; monState.form = null; renderMonitors(); }, { size: 'small' })),
      ui.field('Name', ui.input({ value: f.name, placeholder: 'Orders smoke', maxlength: '80', onInput: (e) => { f.name = e.target.value; } })),
      ui.field('Runs on', ui.seg([['github', 'GitHub Actions'], ['gitlab', 'GitLab CI']], f.provider, (k) => { f.provider = k; f.preview = null; draw(); }, { label: 'Provider' })),
      h('div', { class: 'grid-2' },
        ui.field('Collection', ui.select(state.colList.map((c) => [c.id, c.name]), { value: f.collection, onChange: (e) => { f.collection = e.target.value; f.folder = ''; f.secrets = null; wizard(); } })),
        ui.field('Folder', ui.select([['', 'Whole collection'], ...folders.map((n) => [n, n])], { value: f.folder, onChange: (e) => { f.folder = e.target.value; f.secrets = null; wizard(); } })),
        ui.field('Environment', ui.select([['', 'None'], ...state.envList.map((e) => [e.id, labelWithFolder(e)])], { value: f.environment, onChange: (e) => { f.environment = e.target.value; f.secrets = null; wizard(); } })),
        ui.field('Test data', ui.input({ value: f.iterationData, placeholder: 'data/rows.csv', onInput: (e) => { f.iterationData = e.target.value; }, onchange: () => wizard() }))),
      ui.field('Schedule', ui.select(SCHEDULES, { value: f.schedule, onChange: (e) => { f.schedule = e.target.value; draw(); } })), // seven choices: a list, not segments that spill into a menu
      f.schedule === 'custom' ? ui.field('Cron (5 fields, UTC on GitHub)', ui.input({ code: true, value: f.cron, placeholder: '9 6 * * 1-5', onInput: (e) => { f.cron = e.target.value; } })) : null,
      ui.check({ label: 'Also run on every pull request', help: 'Forks don\'t get secrets, so their runs use only committed values.', checked: f.onPullRequest, onChange: (e) => { f.onPullRequest = e.target.checked; } }),
      ui.field('Notify on failure (optional)', ui.input({ code: true, value: f.notify, placeholder: 'SLACK_WEBHOOK', onInput: (e) => { f.notify = e.target.value.toUpperCase(); } }), { hint: 'Name of the CI secret that holds a webhook URL.' }),
      secretsBox,
      f.preview ? h('div', { class: 'field' }, h('span', { class: 'label' }, f.preview.monitor ? f.preview.monitor.path : 'Workflow file'), h('pre', { class: 'code-block' }, f.preview.content || '')) : null,
      f.preview && f.preview.warnings && f.preview.warnings.length ? f.preview.warnings.map((w) => ui.note(w, 'warn')) : null,
      h('div', { class: 'mon-foot' }, ui.hint('ApiMan writes the file; you review and commit it in Changes.'),
        ui.actions(
          ui.button({ label: 'Preview the file', variant: 'ghost', onClick: () => save(true) }),
          ui.button({ label: m.id ? 'Save changes' : 'Write CI file', onClick: () => save(false) })))].flat().filter((x) => x != null && x !== false)); // replaceChildren would print a null
    requestAnimationFrame(() => $$('.seg', panel).forEach((sg) => fitTabs(sg))); // options that don't fit go into a More menu
  };
  const wizard = async () => {
    f.wizard = null; draw();
    try { f.wizard = await gitApi('POST', '/api/monitors/variables', { collection: f.collection, ...(f.environment ? { environment: f.environment } : {}), ...(f.folder ? { folder: f.folder } : {}), ...(f.iterationData ? { iterationData: f.iterationData } : {}) }); }
    catch (e) { f.wizard = { error: e.message }; }
    draw();
  };
  const save = async (dryRun) => {
    if (!f.name.trim()) { toast('Give the monitor a name first.', 'warn'); return; }
    if (f.schedule === 'none' && !f.onPullRequest) { toast('Pick a schedule, or run it on pull requests.', 'warn'); return; }
    try {
      const r = await gitApi('POST', '/api/monitors', { ...body(), ...(dryRun ? { dryRun: true } : {}) });
      if (dryRun) { f.preview = r; draw(); return; }
      monState.editing = null; monState.form = null;
      afterWrite(r, m.id ? 'Monitor saved' : 'Monitor written');
    } catch (e) { toast(e.message, 'err'); }
  };
  draw();
  if (!f.wizard) wizard();
  return panel;
}

/** A monitor change wrote files: say what to do next, and offer to commit them in Changes. */
async function afterWrite(r, done) {
  const files = (r.files || []).filter((x) => x.action !== 'unchanged');
  await refreshGit({ render: false });
  renderMonitors();
  openDialog({
    title: done,
    body: [
      files.length ? h('table', { class: 'grid' }, h('tbody', null, ...files.map((x) => h('tr', null, h('td', { class: 'mono' }, x.path), h('td', { class: 'tight' }, ui.pill(x.action, x.action === 'deleted' ? 'err' : 'ok')))))) : ui.hint('Nothing changed on disk.'),
      ...(r.manualSteps || []).map((s) => ui.note(s)),
      ...(r.warnings || []).map((w) => ui.note(w, 'warn')),
    ],
    buttons: files.length ? [{ label: 'Review in Changes', primary: true, onClick: () => {
      const prefix = (gitState.info && gitState.info.prefix) || '';
      files.forEach((x) => { const p = prefix && x.path.startsWith(prefix) ? x.path.slice(prefix.length) : x.path; gitState.sel.add(p); });
      gitState.draft = gitState.draft || `${done}: ${files.map((x) => x.path.split('/').pop()).join(', ')}`;
      setSection('changes');
      return true;
    } }] : [],
  });
}

// =====================================================================================================
// Start: the rail, the status bar, and keeping the badge current
// =====================================================================================================
export function initGitUi() {
  $('#railChanges').addEventListener('click', () => setSection('changes'));
  $('#railMonitors').addEventListener('click', () => setSection('monitors'));
  $('#gitStatus').addEventListener('click', () => setSection('changes'));
  if (!isLocal()) return;
  gitApi('GET', '/api/monitors').then(() => { $('#railMonitors').hidden = false; }, () => {}); // only where the server has monitors
  refreshGit();
  // the data folder's files change on disk (saves, the folder watcher): keep the count current, cheaply
  gitState.timer = setInterval(() => { if (document.visibilityState === 'visible') refreshGit({ render: !anyDialogOpen() && !document.activeElement?.closest('.chg-commit'), onlyIfChanged: true }); }, 5000);
}
