// App state: the in-memory store, localStorage cache and its copy in the data folder, the current backend.
import { toast } from './ui.js';
import { applyTheme } from './appearance.js';
import { colObj, envObj } from './vars.js';
import { initResizers } from './resizers.js';

export const ls = {
  get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) {
    try { localStorage.setItem(k, JSON.stringify(v)); } catch { return false; }
    if (STATE_KEYS.includes(k.slice(7)) && k.startsWith('apiman:')) workspace.schedule(); // the data folder keeps a copy
    return true;
  },
};

// Workspace state (settings, open tabs, history, layout…) lives in the data folder, in .apiman/state.json:
// localStorage is only its synchronous cache. OAuth tokens and kept responses stay session-only, never in the folder.
const STATE_KEYS = ['settings', 'activeEnv', 'open', 'history', 'tabs', 'diffIgnore', 'layout', 'codeLang', 'sizeUnit'];
export const workspace = {
  ready: false, // false until the folder's state has been read: nothing is written to it before that
  dirty: false, timer: 0, queue: Promise.resolve(), warned: false,
  snapshot() {
    const snap = {};
    for (const k of STATE_KEYS) {
      try { const v = localStorage.getItem(`apiman:${k}`); if (v !== null) snap[k] = JSON.parse(v); } catch { /* skip */ }
    }
    return snap;
  },
  schedule() {
    this.dirty = true;
    if (!this.ready) return;
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.flush(), 500);
  },
  /** Saves the whole snapshot now (if anything changed). Saves run one after another, so the last one wins. */
  flush(opts = {}) {
    clearTimeout(this.timer);
    if (!this.ready || !this.dirty || !backend || !backend.state) return this.queue;
    this.dirty = false;
    const store = backend.state, snap = this.snapshot();
    this.queue = this.queue.then(() => store.put(snap, opts)).catch((e) => {
      this.dirty = true;
      if (!this.warned) { this.warned = true; toast(`Couldn't save your workspace to the data folder: ${e.message}`, 'err'); }
    });
    return this.queue;
  },
  /** Reads the data folder's state. Present: it wins (copied into localStorage, then re-applied).
   *  Absent: this browser's state is written there (first run). Returns true when the folder had none yet. */
  async load() {
    this.ready = false;
    clearTimeout(this.timer);
    if (!backend.state) { this.ready = true; return false; } // data kept in this browser: nothing to sync
    let saved;
    try { saved = await backend.state.get(); } catch (e) {
      toast(`Couldn't read your workspace from the data folder, so it won't be saved there: ${e.message}`, 'err');
      return false; // stays not ready: never overwrite a file we couldn't read
    }
    if (saved && typeof saved === 'object' && !Array.isArray(saved)) {
      for (const k of STATE_KEYS) {
        try {
          if (saved[k] !== undefined) localStorage.setItem(`apiman:${k}`, JSON.stringify(saved[k]));
          else localStorage.removeItem(`apiman:${k}`);
        } catch { /* storage blocked: the in-memory state below still uses it */ }
      }
      rehydrate();
      this.dirty = false;
      this.ready = true;
      return false;
    }
    this.ready = true;
    this.dirty = true;
    await this.flush();
    return true;
  },
};

/** Re-reads everything start-up took from localStorage (after the data folder's state replaced it). */
function rehydrate() {
  state.settings = { ...DEFAULT_SETTINGS, ...ls.get('apiman:settings', {}) };
  if (backend && backend.mode !== 'local') state.settings.insecure = false;
  state.activeEnv = String(ls.get('apiman:activeEnv', '') || '');
  const open = ls.get('apiman:open', []);
  state.open = new Set(Array.isArray(open) ? open : []);
  const hist = ls.get('apiman:history', []);
  state.history = Array.isArray(hist) ? hist : [];
  state.diffIgnore = String(ls.get('apiman:diffIgnore', '') ?? '');
  if (initResizers.load) initResizers.load();
  applyTheme(); // and the rest of Appearance
}

// =====================================================================================================
// Settings & state
// =====================================================================================================
export const DEFAULT_SETTINGS = {
  theme: 'system', timeout: 60, followRedirects: true, maxRedirects: 10, cookies: true, history: true, insecure: false,
  textScale: 1, codeSize: 13, density: 'comfortable', layout: 'auto', wrap: true,
  densityScale: null, lineHeight: 1.6, tabSize: 2, tabStyle: 'subtle', sendStyle: 'accent', uiFont: 'geist', codeFont: 'geist-mono', accent: 'indigo', accentCustom: '#4f46e5',
  sidePosition: 'left', sideHidden: false,
};

export const state = {
  settings: { ...DEFAULT_SETTINGS, ...ls.get('apiman:settings', {}) },
  colList: [], cols: {},          // collection summaries + loaded docs
  envList: [], envs: {},          // environment summaries + loaded docs (globals.json is the globals doc)
  activeEnv: ls.get('apiman:activeEnv', ''),
  tabs: [], active: -1,
  open: new Set(ls.get('apiman:open', [])),
  view: 'collections',
  filter: '',
  history: ls.get('apiman:history', []),
  diffIgnore: ls.get('apiman:diffIgnore', ''), // Diff: fields to ignore, kept across requests
};
export const GLOBALS_ID = 'globals.json';

export function saveSettings() { ls.set('apiman:settings', state.settings); }
export function saveOpen() { ls.set('apiman:open', [...state.open]); }

export let backend = null; // { mode, collections, environments, state, send }; state is null when data stays in this browser
/** Makes `b` (from makeBackend) the backend every module reads. */
export function setBackend(b) { backend = b; }

export function scopesFor(cid, envId = state.activeEnv) {
  return {
    globals: envObj(state.envs[GLOBALS_ID]),
    collection: colObj(cid && state.cols[cid]),
    environment: envObj(envId && state.envs[envId]),
    local: {},
  };
}
/** Automation's own window (#automation): it never saves the API client's tabs (they're the main window's, and would be stale). */
export const automationWin = { only: location.hash === '#automation', aside: false };
