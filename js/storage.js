// Storage backends: the local server, this browser (IndexedDB) or a folder picked in the browser; sending.
import { bufToB64, isLocalHost } from './util.js';
import { ls, state } from './state.js';

// =====================================================================================================
// Storage backends
// =====================================================================================================
export const KINDS = {
  collections: {
    validate(d) {
      if (!(d && typeof d === 'object' && d.info && typeof d.info.name === 'string' && Array.isArray(d.item))) {
        throw new Error('Not a Postman v2 collection (needs info.name and item[]). In Postman: Export, then Collection v2.1.');
      }
    },
    nameOf: (d) => d.info.name,
  },
  environments: {
    validate(d) {
      if (!(d && typeof d === 'object' && typeof d.name === 'string' && Array.isArray(d.values))) {
        throw new Error('Not a Postman environment (needs name and values[]).');
      }
    },
    nameOf: (d) => d.name,
  },
};

function newDocId(name, exists) {
  let base = String(name).replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^[-._]+|[-.]+$/g, '').slice(0, 80) || 'untitled';
  if (base.toLowerCase() === 'globals') base = 'globals-env'; // globals.json is the Globals document
  let id = `${base}.json`;
  for (let n = 2; exists(id.toLowerCase()); n++) id = `${base}-${n}.json`; // file systems on macOS/Windows ignore case
  return id;
}

export const API_TOKEN = (() => { const m = document.querySelector('meta[name="apiman-token"]'); const v = m && m.content; return v && v !== '__APIMAN_TOKEN__' ? v : ''; })();
const lastPutAt = new Map(); // path -> time the last successful write finished
export async function api(method, path, body, signal, headers = {}, retried = false) {
  if (method !== 'GET') lastWriteAt = Date.now();
  const started = performance.now();
  const r = await fetch(path, {
    method,
    signal,
    headers: { ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}), ...(API_TOKEN ? { 'X-ApiMan-Token': API_TOKEN } : {}), ...headers },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(data.error || r.statusText), { status: r.status, conflict: r.status === 409 });
  if (method === 'PUT') lastPutAt.set(path, performance.now());
  // A GET that raced a later save of ours may carry the old body: fetch again rather than use stale data.
  if (method === 'GET' && !retried && (lastPutAt.get(path) || 0) > started) return api(method, path, body, signal, headers, true);
  if (api.onVersion && r.headers.get('X-Version')) api.onVersion(path, r.headers.get('X-Version'));
  return data;
}

const versions = new Map(); // document path -> version the server last told us about
api.onVersion = (path, v) => versions.set(path, v);
function serverStore(kind) {
  const base = `/api/${kind}`;
  return {
    list: () => api('GET', base),
    get: (id) => api('GET', `${base}/${encodeURIComponent(id)}`),
    // If-Match: refuse to overwrite a file another window changed since we loaded it
    put: (id, d) => { const p = `${base}/${encodeURIComponent(id)}`; return api('PUT', p, d, undefined, versions.has(p) ? { 'If-Match': versions.get(p) } : {}); },
    create: async (d, folder = '') => (await api('POST', base, { document: d, ...(folder ? { folder } : {}) })).id,
    remove: (id) => api('DELETE', `${base}/${encodeURIComponent(id)}`),
  };
}

export function browserStore(kind) {
  const key = `apiman:${kind}`;
  const seen = new Map(); // id -> JSON we last read or wrote (another tab's save changes it)
  const { validate, nameOf } = KINDS[kind];
  const read = () => ls.get(key, {});
  const write = (all) => {
    if (!ls.set(key, all)) throw new Error('Browser storage is full or blocked. Use a folder (Chrome/Edge) or run ApiMan locally.');
  };
  return {
    async list() { return Object.entries(read()).map(([id, d]) => ({ id, name: nameOf(d), folder: '' })).sort((a, b) => a.name.localeCompare(b.name)); }, // flat: no folders here
    async get(id) { const d = read()[id]; if (!d) throw new Error('Not found'); seen.set(id, JSON.stringify(d)); return d; },
    async put(id, d) {
      validate(d);
      const all = read();
      if (all[id] && seen.has(id) && JSON.stringify(all[id]) !== seen.get(id)) {
        throw Object.assign(new Error('This document was changed in another tab.'), { status: 409, conflict: true });
      }
      all[id] = d; write(all); seen.set(id, JSON.stringify(d));
    },
    async create(d) { validate(d); const all = read(); const id = newDocId(nameOf(d), (x) => Object.keys(all).some((k) => k.toLowerCase() === x)); all[id] = d; write(all); return id; },
    async remove(id) { const all = read(); delete all[id]; write(all); },
  };
}

// Data-folder discovery (contract: nested folders). The same rules as server.py: walk the folder, skip dot folders and
// node_modules, at most 8 folder levels, 5000 .json files, 20 MB a file; a file is a collection or an environment by
// its content, never by its name or place (Postman's X.postman_collection.json exports just work).
// Names as server.py accepts them: a letter or digit first (any script), then letters, digits, marks and _ .()+,&@'!#[]~-
// ("Équipe (2024)/Orders (v2).json", "R&D + QA [old].json").
const DOC_FILE_RE = /^[\p{L}\p{N}][\p{L}\p{N}\p{M}_ .()+,&@'!#[\]~-]{0,120}\.json$/u;
const DIR_SEG_RE = /^[\p{L}\p{N}][\p{L}\p{N}\p{M}_ .()+,&@'!#[\]~-]{0,120}$/u;
const SCAN = { depth: 8, files: 5000, bytes: 20 * 1024 * 1024 };
function classifyDoc(d) {
  if (!d || typeof d !== 'object' || Array.isArray(d)) return null;
  if (d.info && typeof d.info === 'object' && !Array.isArray(d.info) && Array.isArray(d.item)) return 'collections';
  if (Array.isArray(d.values) && !('item' in d)) return 'environments';
  return null;
}
/** "payments/v2/Refunds.json" -> "payments/v2"; an environment's bare id ("Staging.json") or "./Local.json" -> "". */
function folderOfId(id) { const s = String(id).replace(/^\.\//, ''); const i = s.lastIndexOf('/'); return i === -1 ? '' : s.slice(0, i); }
export const entryFolder = (e) => (typeof e.folder === 'string' ? e.folder : folderOfId(e.id));
/** A folder path ("" or "a/b"): every segment a valid file-system name, at most 8 levels. Returns its segments. */
function cleanFolder(folder) {
  const segs = String(folder || '').split('/').filter(Boolean);
  if (segs.length > SCAN.depth || segs.some((s) => !DIR_SEG_RE.test(s))) throw new Error(`Not a usable folder: ${folder}`);
  return segs;
}
const folderScans = new WeakMap(); // root handle -> Map(path -> { modified, size, kind, name }): files are parsed again only when they change
async function scanFolder(rootDir) {
  if (!folderScans.has(rootDir)) folderScans.set(rootDir, new Map());
  const cache = folderScans.get(rootDir);
  const found = [];
  let files = 0;
  const walk = async (dir, segs) => {
    const entries = [];
    for await (const [name, handle] of dir.entries()) entries.push([name, handle]);
    entries.sort((a, b) => a[0].localeCompare(b[0]));
    for (const [name, handle] of entries) {
      if (files >= SCAN.files) return;
      if (handle.kind === 'directory') {
        if (name.startsWith('.') || name === 'node_modules' || !DIR_SEG_RE.test(name) || segs.length >= SCAN.depth) continue;
        await walk(handle, [...segs, name]);
      } else if (DOC_FILE_RE.test(name)) {
        files++;
        const path = [...segs, name].join('/');
        try {
          const f = await handle.getFile();
          if (f.size > SCAN.bytes) continue;
          let hit = cache.get(path);
          if (!hit || hit.modified !== f.lastModified || hit.size !== f.size) {
            let kind = null, label = '';
            try {
              const d = JSON.parse(await f.text());
              kind = classifyDoc(d);
              const n = kind === 'collections' ? d.info.name : kind === 'environments' ? d.name : '';
              label = typeof n === 'string' && n.trim() ? n : name.replace(/\.json$/, '');
            } catch { /* not JSON: not ours */ }
            hit = { modified: f.lastModified, size: f.size, kind, name: label };
            cache.set(path, hit);
          }
          if (hit.kind) found.push({ segs, file: name, kind: hit.kind, name: hit.name });
        } catch { /* unreadable: skipped */ }
      }
    }
  };
  await walk(rootDir, []);
  return found;
}

/** Website mode with a folder: the same ids as server.py (collections: path in the folder; environments: a bare name
 *  directly in environments/, otherwise the path, "./" in front when it has no "/"). */
function folderStore(rootDir, kind) {
  const { validate, nameOf } = KINDS[kind];
  const envs = kind === 'environments';
  const idOf = (segs, file) => (envs && segs.length === 1 && segs[0] === 'environments' ? file
    : segs.length ? [...segs, file].join('/') : envs ? `./${file}` : file);
  const where = (id) => { // id -> [folder segments, file name]
    const s = String(id);
    const parts = envs && !s.includes('/') ? ['environments', s] : s.replace(/^\.\//, '').split('/');
    const file = parts.pop();
    if (!DOC_FILE_RE.test(file)) throw new Error('Invalid id');
    return [cleanFolder(parts.join('/')), file];
  };
  const dirOf = async (segs, create = false) => { let d = rootDir; for (const s of segs) d = await d.getDirectoryHandle(s, { create }); return d; };
  const namesIn = async (dir) => { const out = []; for await (const [n] of dir.entries()) out.push(n); return out; };
  const read = async (id) => { const [segs, file] = where(id); return JSON.parse(await (await (await (await dirOf(segs)).getFileHandle(file)).getFile()).text()); };
  const write = async (segs, file, d) => {
    const dir = await dirOf(segs, true);
    const clash = (await namesIn(dir)).find((n) => n !== file && n.toLowerCase() === file.toLowerCase()); // macOS/Windows ignore case
    if (clash) throw new Error(`Invalid id: ${clash} already exists`);
    const w = await (await dir.getFileHandle(file, { create: true })).createWritable(); // an existing file is written in place
    await w.write(JSON.stringify(d, null, 2));
    await w.close();
  };
  return {
    async list() {
      return (await scanFolder(rootDir)).filter((f) => f.kind === kind).map((f) => {
        const id = idOf(f.segs, f.file);
        return { id, name: f.name, folder: folderOfId(id) };
      }).sort((a, b) => a.folder.localeCompare(b.folder) || a.name.localeCompare(b.name));
    },
    get: read,
    async put(id, d) { validate(d); const [segs, file] = where(id); await write(segs, file, d); },
    async create(d, folder = '') {
      validate(d);
      let segs = cleanFolder(folder);
      if (envs && !segs.length) segs = ['environments']; // environments go to environments/ unless a folder is chosen
      let names = [];
      try { names = (await namesIn(await dirOf(segs))).map((n) => n.toLowerCase()); } catch { /* a new folder */ }
      const file = newDocId(nameOf(d), (x) => names.includes(x));
      await write(segs, file, d);
      return idOf(segs, file);
    },
    async remove(id) { const [segs, file] = where(id); await (await dirOf(segs)).removeEntry(file); },
  };
}

/** Workspace state in the data folder (contract: backend.state). Local mode: the server's /api/state. */
function serverState() {
  return {
    get: async () => (await api('GET', '/api/state')).state ?? null,
    async put(obj, { unloading = false } = {}) {
      const body = JSON.stringify(obj);
      const r = await fetch('/api/state', { // keepalive lets a save started while the page closes finish (browsers cap it at 64 KB)
        method: 'PUT', body, keepalive: unloading && body.length < 60000,
        headers: { 'Content-Type': 'application/json', ...(API_TOKEN ? { 'X-ApiMan-Token': API_TOKEN } : {}) },
      });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText);
    },
  };
}
/** Website mode with a folder: <folder>/.apiman/state.json, through the directory handle. */
function folderState(rootDir) {
  const missing = (e) => { if (e.name === 'NotFoundError') return null; throw e; };
  return {
    async get() {
      const dir = await rootDir.getDirectoryHandle('.apiman').catch(missing);
      const file = dir && await dir.getFileHandle('state.json').catch(missing);
      if (!file) return null;
      const v = JSON.parse(await (await file.getFile()).text());
      return v && typeof v === 'object' && !Array.isArray(v) ? v : null;
    },
    async put(obj) {
      const dir = await rootDir.getDirectoryHandle('.apiman', { create: true });
      await dir.getFileHandle('.gitignore').catch(async () => { // history and tabs can hold tokens: git never picks this folder up
        const g = await (await dir.getFileHandle('.gitignore', { create: true })).createWritable();
        await g.write("# ApiMan's private, local-only state\n*\n");
        await g.close();
      });
      const w = await (await dir.getFileHandle('state.json', { create: true })).createWritable(); // replaced as a whole on close
      await w.write(JSON.stringify(obj));
      await w.close();
    },
  };
}

// The chosen folder handle survives reloads in IndexedDB (localStorage can't hold it).
export function idbHandle(op, value) {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open('apiman', 1);
    open.onupgradeneeded = () => open.result.createObjectStore('kv');
    open.onerror = () => reject(open.error);
    open.onsuccess = () => {
      const tx = open.result.transaction('kv', op === 'get' ? 'readonly' : 'readwrite');
      const req = op === 'get' ? tx.objectStore('kv').get('dir') : tx.objectStore('kv').put(value, 'dir');
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    };
  });
}

// ---------- sending ----------
/** Turns the wire body descriptor into something fetch() can send. */
async function materializeBody(body) {
  if (!body || body.kind === 'none') return { payload: undefined };
  if (body.kind === 'text') return { payload: body.text };
  if (body.kind === 'file') return { payload: body.file };
  const fd = new FormData();
  for (const f of body.fields) f.file ? fd.append(f.key, f.file, f.file.name) : fd.append(f.key, f.value);
  return { payload: fd, isForm: true };
}

async function serverSend(wire, signal) {
  const spec = {
    method: wire.method, url: wire.url, headers: wire.headers,
    timeout: state.settings.timeout, followRedirects: wire.followRedirects ?? state.settings.followRedirects, insecure: state.settings.insecure,
    maxRedirects: state.settings.maxRedirects || 10, cookies: wire.cookies ?? state.settings.cookies !== false,
  };
  const { payload, isForm } = await materializeBody(wire.body);
  if (typeof payload === 'string') spec.body = payload;
  else if (payload) {
    const r = new Response(payload); // encodes multipart with a boundary for FormData
    spec.bodyBase64 = bufToB64(await r.arrayBuffer());
    if (isForm) {
      spec.headers = spec.headers.filter(([k]) => k.toLowerCase() !== 'content-type');
      spec.headers.push(['Content-Type', r.headers.get('content-type')]);
    }
  }
  spec.stream = true; // a text/event-stream answer comes back at once with a stream id: followed below
  const res = await api('POST', '/api/send', spec, signal);
  return res.streamId ? followStream(res, signal) : res;
}

/** Streams being followed, by the send's AbortSignal: { onData(text), setStop(fn) } from whoever sent it (the editor). */
export const streamHooks = new WeakMap();
/** Read a streaming response (Server-Sent Events) until it ends or is stopped; the answer is the whole text. */
async function followStream(res, signal) {
  const hook = (signal && streamHooks.get(signal)) || {};
  const stop = () => api('POST', `/api/stream/${res.streamId}/stop`, {}).catch(() => {});
  if (hook.setStop) hook.setStop(stop);
  if (signal) signal.addEventListener('abort', stop, { once: true });
  let text = '', from = 0, last = { size: 0, ms: 0, note: null }, lostNote = null, capped = false;
  const t0 = Date.now();
  for (;;) {
    // nobody watching (the Runner): an endless stream is read for at most 30 s, so a run can't hang on it
    if (!hook.onData && !capped && Date.now() - t0 > 30000) { capped = true; stop(); }
    let part;
    try { part = await api('GET', `/api/stream/${res.streamId}?from=${from}`); } catch (e) { lostNote = `Lost track of the stream: ${e.message}`; break; }
    text += part.chunks.join('');
    from = part.next; last = part;
    if (part.chunks.length && hook.onData) hook.onData(text);
    if (part.done) break;
  }
  if (hook.setStop) hook.setStop(null);
  const note = lostNote || (last.note && last.note !== 'Stopped.' ? last.note : null);
  return { ...res, body: text, size: last.size || text.length, timeMs: res.timeMs + (last.ms || 0), streamed: true,
    notes: [...(res.notes || []), ...(note ? [note] : []), ...(last.note === 'Stopped.' ? [capped ? 'The stream was still open after 30 s, so the run read what had arrived and went on.' : 'You stopped the stream: this is what had arrived.'] : [])] };
}

async function browserSend(wire, signal) {
  const target = new URL(wire.url);
  if (location.protocol === 'https:' && target.protocol === 'http:' && !isLocalHost(target.hostname)) {
    return { error: 'Browsers block plain http:// APIs from a secure page. Use https://, or run ApiMan locally (python3 server.py).' };
  }
  const { payload, isForm } = await materializeBody(wire.body);
  const noBody = ['GET', 'HEAD'].includes(wire.method);
  const SAFE = ['accept', 'accept-language', 'content-language', 'content-type'];
  const carriesSecrets = wire.headers.some(([k]) => !SAFE.includes(k.toLowerCase()));
  const headers = wire.headers.filter(([k]) => !(isForm && k.toLowerCase() === 'content-type'));
  const timeout = AbortSignal.timeout ? AbortSignal.timeout(state.settings.timeout * 1000) : null;
  const sig = signal && timeout && AbortSignal.any ? AbortSignal.any([signal, timeout]) : (signal || timeout);
  const start = performance.now();
  let r;
  try {
    r = await fetch(wire.url, {
      method: wire.method, headers, body: noBody ? undefined : payload,
      // fetch only strips Authorization on cross-site redirects; custom headers (X-Api-Key, ...) would follow.
      credentials: 'omit', redirect: (wire.followRedirects ?? state.settings.followRedirects) && !carriesSecrets ? 'follow' : 'manual', signal: sig,
    });
  } catch (e) {
    if (e.name === 'TimeoutError') return { error: `No response within ${state.settings.timeout} s.` };
    if (e.name === 'AbortError') return { error: 'Request cancelled.' };
    return { error: `The browser couldn't complete this request. Either ${target.host} doesn't allow cross-site requests (CORS), `
      + 'or it isn\'t reachable from here. Run ApiMan locally (python3 server.py) to call any API without CORS limits.' };
  }
  if (r.type === 'opaqueredirect') {
    if (wire.followRedirects === false) return { error: 'The API answered with a redirect, which is not followed here. Browsers hide redirect details; run ApiMan locally to see them.' };
    return { error: state.settings.followRedirects
      ? 'The API answered with a redirect. ApiMan did not follow it because this request carries headers such as Authorization or API keys, which a browser could forward to another site. Run ApiMan locally to follow redirects safely.'
      : 'The API answered with a redirect, and "Follow redirects" is off in Settings. Browsers hide redirect details; run ApiMan locally to see them.' };
  }
  const buf = await r.arrayBuffer();
  let text = null;
  try { text = new TextDecoder('utf-8', { fatal: true }).decode(buf); } catch { /* binary */ }
  return {
    status: r.status, reason: r.statusText, headers: [...r.headers], body: text, binary: text === null,
    bodyBase64: text === null ? bufToB64(buf) : null, size: buf.byteLength, truncated: false,
    timeMs: Math.round(performance.now() - start), finalUrl: r.url, redirectStripped: [],
    notes: noBody && payload !== undefined ? ['Browsers can\'t send a body with GET/HEAD; it was left out.'] : [],
  };
}
export let lastWriteAt = 0; // our own last write: a change it makes on disk isn't news

export function makeBackend(mode, dir) {
  if (mode === 'local') return { mode, collections: serverStore('collections'), environments: serverStore('environments'), state: serverState(), send: serverSend };
  if (dir) return { mode, dir, collections: folderStore(dir, 'collections'), environments: folderStore(dir, 'environments'), state: folderState(dir), send: browserSend };
  return { mode, collections: browserStore('collections'), environments: browserStore('environments'), state: null, send: browserSend };
}
