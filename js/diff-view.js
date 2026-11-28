// The response Diff tab.
import { $, download, h } from './dom.js';
import { b64ToBytes, cx, debounce, fmtMs, fmtSize } from './util.js';
import { toast, ui } from './ui.js';
import { ls, state } from './state.js';
import { execute } from './execute.js';
import { cur } from './tabs.js';
import { labelWithFolder } from './sidebar.js';
import { contentType } from './response.js';
import { compareOuts, diffCount } from './diff.js';
import { ask } from './dialog.js';

function diffBaseline(t) {
  const w = t.diffWith || 'prev';
  if (w === 'pinned') return t.pinned ? { out: t.pinned, label: 'Pinned' } : null;
  if (w.startsWith('env:')) {
    const id = w.slice(4);
    const o = t.envOuts && t.envOuts[id];
    const name = id ? (state.envs[id] && state.envs[id].name) || 'Removed environment' : 'No environment';
    return o ? { out: o, label: name, envId: id, pending: o.pending } : { out: null, label: name, envId: id };
  }
  return t.prevOut && t.prevOut.res && !t.prevOut.error ? { out: t.prevOut, label: 'Previous' } : null;
}

async function runInEnv(t, envId) {
  t.envOuts = t.envOuts || {};
  t.envOuts[envId] = { pending: true };
  renderDiff();
  const out = await execute({ ed: t.ed, cid: t.cid, itemId: t.itemId, persist: false, envId,
    ask: (m, title = 'Review this script change') => ask({ title, message: m, ok: 'Allow', danger: true, pre: true }) });
  t.envOuts[envId] = out;
  if (cur() === t) renderDiff();
}

export function renderDiff() {
  const t = cur();
  const root = $('#respDiff');
  const cnt = $('#cntRDiff');
  if (!t || !root) return;
  const out = t.out;
  cnt.textContent = '';
  cnt.className = 'count';
  const activeName = state.activeEnv && state.envs[state.activeEnv] ? state.envs[state.activeEnv].name : 'No environment';
  const hasOut = out && out.res && !out.error;
  const base = diffBaseline(t);
  // Toolbar: the same .pane-tools row as the Body view (select, filter, then text actions on the right).
  const envChoices = [...(state.activeEnv ? [{ id: '', name: 'No environment' }] : []), ...state.envList.filter((e) => e.id !== state.activeEnv)];
  const picker = ui.select([
    ['prev', 'vs previous response'],
    ['pinned', t.pinned ? `vs pinned (${t.pinned.res.status}, ${new Date(t.pinned.pinnedAt).toLocaleTimeString([], { hour12: false })})` : 'vs pinned (pin one first)', t.pinned ? {} : { disabled: true }],
    ...(envChoices.length ? [{ group: `Send again with another environment (now: ${activeName})`, options: envChoices.map((e) => [`env:${e.id}`, `vs ${e.id ? labelWithFolder(e) : e.name}`]) }] : []),
  ], { size: 'small', 'aria-label': 'Compare the latest response with', title: 'Compare the latest response with…', onChange: (e) => { t.diffWith = e.target.value; renderDiff(); } });
  picker.value = t.diffWith || 'prev';
  if (picker.value !== (t.diffWith || 'prev')) { t.diffWith = 'prev'; picker.value = 'prev'; }
  const ignoreIn = ui.input({ type: 'search', size: 'small', id: 'diffIgnore', spellcheck: 'false', 'aria-label': 'Fields to ignore', placeholder: 'Ignore fields',
    title: 'Comma-separated: a name (updatedAt) ignores it anywhere, a path (data.items[*].etag) ignores that path', value: state.diffIgnore || '',
    onInput: debounce((e) => { state.diffIgnore = e.target.value; ls.set('apiman:diffIgnore', state.diffIgnore); renderDiff(); requestAnimationFrame(() => { const el = $('#diffIgnore'); if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length); } }); }, 350) });
  const bar = ui.toolbar([picker, ignoreIn], [
    base && base.envId !== undefined && base.out && !base.pending ? ui.button({ label: 'Resend', variant: 'ghost', size: 'small', title: `Send this request with ${base.label} again`, onClick: () => runInEnv(t, base.envId) }) : null,
    ui.button({ label: 'Pin', variant: 'ghost', size: 'small', disabled: !hasOut, title: 'Keep this response to compare later responses with',
      onClick: () => { t.pinned = { ...out, pinnedAt: Date.now() }; t.diffWith = 'pinned'; toast('Pinned'); renderDiff(); } }),
  ].filter(Boolean));
  const body = [];
  const empty = (o) => body.push(ui.emptyPane({ icon: 'compare', ...o }));
  if (!hasOut) {
    empty({ title: 'Nothing to compare yet', text: 'Send the request. Each response is compared with the previous one, a pinned one, or the same request sent with another environment.' });
  } else if (base && base.envId !== undefined && (!base.out || base.pending)) {
    if (base.pending) empty({ title: `Sending with ${base.label}…` });
    else empty({ title: `Compare with ${base.label}`, text: `Sends this request again with the variables of ${base.label} and compares the two responses. Scripts' variable changes aren't saved.`,
      actions: [ui.button({ label: `Send with ${base.label}`, size: 'small', onClick: () => runInEnv(t, base.envId) })] });
  } else if (!base) {
    empty(t.diffWith === 'pinned' ? { title: 'No pinned response', text: 'Pin a response to compare later ones with it.' } : { title: 'One response so far', text: 'Send again to compare the next response with this one, or pin this one.' });
  } else if (base.out.error || !base.out.res) {
    body.push(ui.note(`The ${base.label} request failed: ${base.out.error || 'no response'}`, 'err'));
    if (base.envId !== undefined) body.push(ui.actions(ui.button({ label: 'Try again', size: 'small', onClick: () => runInEnv(t, base.envId) })));
  } else {
    const r = compareOuts(base.out, out, state.diffIgnore);
    const n = diffCount(r);
    cnt.textContent = String(n);
    cnt.className = cx('count', !n && 'ok');
    const left = base.label, right = base.envId !== undefined ? activeName : 'latest';
    const pair = (x, y, fmt) => (x === y ? fmt(y) : ui.value(`${fmt(x)} → ${fmt(y)}`));
    body.push(ui.hint([`${left} → ${right}: status `, pair(r.status[0], r.status[1], String), ', time ', pair(r.time[0], r.time[1], fmtMs), ', size ', pair(r.size[0], r.size[1], fmtSize)]));
    const val = (v) => (v === undefined ? '–' : JSON.stringify(v));
    const short = (s) => (s.length > 300 ? s.slice(0, 300) + '…' : s);
    // One change per row, like the Tests tab: pill, what changed, then before → after.
    const row = (type, name, before, after) => ui.result(type === 'added' ? 'ok' : type === 'removed' ? 'err' : 'warn', type[0].toUpperCase() + type.slice(1),
      h('span', { class: 'mono' }, name), h('span', { class: 'mono' }, before, ' → ', after));
    const section = (title, summary, extra) => ui.sectionHead(title, summary, extra);
    const b = r.body;
    if (b.kind === 'json') {
      const view = t.diffView || 'fields';
      const toggle = ui.seg([['fields', 'Fields'], ['lines', 'Lines']], view, (k) => { t.diffView = k; renderDiff(); }, { label: 'Diff view' });
      body.push(section('Body', `${b.changes.length ? `${b.changes.length}${b.truncated ? '+' : ''} change${b.changes.length === 1 ? '' : 's'}` : 'same JSON'}${b.ignored ? `, ${b.ignored} ignored` : ''}`, toggle));
      if (view === 'lines') body.push(renderLineDiff(b.lines(), left, right));
      else body.push(...b.changes.map((c) => row(c.type, c.path || '(root)', c.note ? '' : short(val(c.before)), c.note || short(val(c.after)))));
      if (b.truncated && view !== 'lines') body.push(ui.hint('Showing the first 1000 changes.'));
    } else if (b.kind === 'text') {
      body.push(section('Body', b.count ? `${b.count} changed line${b.count === 1 ? '' : 's'}` : 'same text'));
      if (b.count) body.push(renderLineDiff(b.lines(), left, right));
    } else {
      body.push(section('Body', `${b.same ? 'same' : 'different'}${b.kind === 'large' ? ' (too large to compare here)' : ' (binary)'}`));
    }
    body.push(section('Headers', `${r.headers.length ? `${r.headers.length} changed` : 'same'}${r.hiddenHeaders ? `, ${r.hiddenHeaders} that change every time not shown` : ''}`));
    body.push(...r.headers.map((c) => row(c.type, c.name, short(c.before ?? '–'), short(c.after ?? '–'))));
  }
  root.replaceChildren(bar, ...body);
}

export function renderLineDiff({ ops, coarse }, leftLabel, rightLabel) {
  const CONTEXT = 3;
  const rows = [];
  let ln = 0, rn = 0;
  const keep = ops.map((o, i) => o[0] !== ' ' || ops.slice(Math.max(0, i - CONTEXT), i + CONTEXT + 1).some((x) => x[0] !== ' '));
  for (let i = 0; i < ops.length; i++) {
    const [op, text] = ops[i];
    if (!keep[i]) {
      let j = i; while (j < ops.length && !keep[j]) j++;
      const skipped = j - i;
      const from = i;
      const row = h('tr', { class: 'gap' }, h('td', { colspan: 3 }, ui.button({ label: `Show ${skipped} unchanged line${skipped === 1 ? '' : 's'}`, variant: 'ghost', size: 'small', onClick: () => {
        const extra = [];
        let a = ln0, b = rn0;
        for (let k = from; k < from + skipped; k++) { a++; b++; extra.push(h('tr', null, h('td', { class: 'n' }, String(a)), h('td', { class: 'n' }, String(b)), h('td', { class: 'mono' }, ops[k][1]))); }
        row.replaceWith(...extra);
      } })));
      const ln0 = ln, rn0 = rn;
      rows.push(row);
      ln += skipped; rn += skipped; i = j - 1;
      continue;
    }
    if (op !== '+') ln++;
    if (op !== '-') rn++;
    rows.push(h('tr', { class: op === '+' ? 'ins' : op === '-' ? 'del' : '' }, h('td', { class: 'n' }, op === '+' ? '' : String(ln)), h('td', { class: 'n' }, op === '-' ? '' : String(rn)),
      h('td', { class: 'mono' }, h('span', { class: 'sign', 'aria-hidden': 'true' }, op === ' ' ? ' ' : op), text)));
  }
  return h('div', { class: 'line-diff' },
    coarse ? ui.hint('Too many changed lines to align precisely; showing removed then added lines.') : null,
    h('table', { 'aria-label': `Line changes from ${leftLabel} to ${rightLabel}` }, h('tbody', null, rows)));
}

export function saveBody() {
  const t = cur();
  const res = t && t.out && t.out.res;
  if (!res) return;
  const ct = contentType(res).split(';')[0];
  const ext = { 'application/json': 'json', 'text/html': 'html', 'application/xml': 'xml', 'text/xml': 'xml', 'text/plain': 'txt', 'image/png': 'png', 'image/jpeg': 'jpg', 'image/gif': 'gif', 'application/pdf': 'pdf', 'text/csv': 'csv' }[ct] || (res.binary ? 'bin' : 'txt');
  const name = `${(t.ed.name || 'response').replace(/[^\w.-]+/g, '-')}.${ext}`;
  download(name, res.binary ? new Blob([b64ToBytes(res.bodyBase64 || '')], { type: ct }) : res.body, ct || 'text/plain');
}
