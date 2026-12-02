// In-app updates (docs/updater-integration.md §4): the header's Update button and its dialog, on /api/update.
// The desktop app only: a source checkout answers {"enabled": false} and nothing shows.
import { $, h } from './dom.js';
import { toast, ui } from './ui.js';
import { closeDialog, openDialog } from './dialog.js';
import { api } from './storage.js';

let up = null;            // the updater's state, as /api/update last said
let poll = null;          // the 500 ms poll while downloading or installing
let dialogOpen = false;   // our dialog is the one showing
let bar = null, line = null;
const told = new Set();   // toasts already shown this session (one per version and state)
const BUSY = ['downloading', 'installing'];

async function call(method, path, { quiet = method === 'GET' } = {}) {
  try { up = await api(method, path, method === 'GET' ? undefined : {}); } catch (e) { if (!quiet) toast(e.message, e.status === 409 ? 'warn' : 'err'); }
  render();
  return up;
}

/** The header button, the once-per-version toasts, and the poll while a download runs. */
function render() {
  const btn = $('#btnUpdate');
  const s = up && up.enabled ? up.status : null;
  if (btn) {
    btn.hidden = !s || !['available', 'downloading', 'installing', 'ready', 'restart'].includes(s) && !(s === 'error' && up.latest);
    $('#btnUpdateLabel').textContent = s === 'restart' ? 'Restart to update' : s === 'downloading' ? `Updating ${Math.round((up.progress || 0) * 100)}%` : s === 'installing' ? 'Installing…' : 'Update';
  }
  if (s === 'available' && !told.has(`a${up.latest}`)) { told.add(`a${up.latest}`); toast(`ApiMan ${up.latest} is available.`, 'muted'); }
  if (s === 'restart' && !dialogOpen && !told.has(`r${up.latest}`)) { told.add(`r${up.latest}`); toast(`ApiMan ${up.latest} is ready. Restart to finish.`, 'warn'); }
  if (BUSY.includes(s) && !poll) {
    poll = setInterval(async () => {
      await call('GET', '/api/update');
      if (BUSY.includes(up && up.status)) { if (dialogOpen) progress(); return; }
      clearInterval(poll); poll = null;
      if (dialogOpen) showUpdate(); // the next step: restart, or what went wrong
    }, 500);
  }
}

function progress() {
  if (!bar || !up) return;
  const installing = up.status === 'installing';
  bar.firstChild.style.width = `${installing ? 100 : Math.round((up.progress || 0) * 100)}%`;
  line.textContent = installing ? 'Installing…' : `Downloading ${up.latest}… ${Math.round((up.progress || 0) * 100)}%`;
}

/** The "Update ApiMan" dialog, in the step the update is at. */
export function showUpdate() {
  if (!up || !up.enabled) return;
  if (dialogOpen && $('#dlg').open) closeDialog();
  const s = up.status;
  const closed = () => { dialogOpen = false; bar = null; };
  dialogOpen = true;
  if (BUSY.includes(s)) {
    line = ui.hint(''); bar = ui.progress();
    openDialog({ title: 'Update ApiMan', background: true, body: [line, bar, ui.hint('You can close this: the download carries on, and the header button shows how far it is.')], cancel: 'Close', onClose: closed,
      buttons: [{ label: 'Cancel download', left: true, onClick: async () => { await call('POST', '/api/update/cancel', { quiet: false }); showUpdate(); return false; } }] });
    progress();
    return;
  }
  if (s === 'restart') {
    openDialog({ title: 'Update ApiMan', background: true, confirm: true, onClose: closed, cancel: 'Later',
      body: [ui.hint(`ApiMan ${up.latest} is installed. Restart to start using it. Your tabs and unsaved work are kept as on any restart.`)],
      buttons: [{ label: 'Restart now', primary: true, onClick: async () => {
        try { await api('POST', '/api/update/restart', {}); } catch (e) { toast(e.message, 'err'); return false; }
        toast('Restarting… ApiMan opens again in a few seconds.', 'muted');
        return true;
      } }] });
    return;
  }
  if (s === 'available' || s === 'error' || s === 'ready') {
    openDialog({ title: 'Update ApiMan', background: true, onClose: closed, cancel: 'Not now',
      body: [
        ui.hint(`Version ${up.latest} is available. You have ${up.current}.`),
        s === 'error' && up.error ? ui.note(up.error, 'err') : null,
        h('p', { class: 'hint pre-line' }, up.notes || 'No release notes.'),
        ui.hint('Your collections and settings aren\'t touched.'),
      ],
      buttons: [
        ...(s === 'error' && up.url ? [{ label: 'Open download page', left: true, onClick: () => { window.open(up.url, '_blank', 'noopener'); return false; } }] : []),
        { label: s === 'ready' ? 'Install' : s === 'error' ? 'Try again' : 'Download', primary: true, onClick: async () => {
          await call('POST', s === 'ready' ? '/api/update/install' : '/api/update/download', { quiet: false }); showUpdate(); return false;
        } },
      ] });
  }
}

/** "Check for updates" (the palette): ask GitHub now. */
export async function checkForUpdates() {
  const s = await call('POST', '/api/update/check', { quiet: false });
  if (!s || !s.enabled) { toast('Updates come with the desktop app; this copy runs from source.', 'muted'); return; }
  if (['available', 'restart', 'error', 'ready'].includes(s.status) && s.latest) showUpdate();
  else toast(`You have the latest version (${s.current}).`, 'ok');
}

export function initUpdates() {
  $('#btnUpdate').addEventListener('click', showUpdate);
  call('GET', '/api/update');
  setInterval(() => call('GET', '/api/update'), 3 * 3600 * 1000); // and again every few hours while the app is open
}
