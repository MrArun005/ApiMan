// UI components (DESIGN.md §3): the ui.* builders feature code uses for every control, and toasts.
import { $, $$, h, icon, refreshEditors } from './dom.js';
import { cx, smoothPath, uid, xmlText } from './util.js';

// =====================================================================================================
// UI components (DESIGN.md §3). Feature code builds every control through these: nothing else creates
// buttons, inputs, selects or textareas, and every class here is in tools/design-system.json.
// =====================================================================================================
const TONES = ['ok', 'warn', 'err', 'muted', 'live'];
const toneOf = (t) => (TONES.includes(t) ? t : '');
export const ui = {
  /** Button. variant: '' | 'primary' | 'ghost' | 'danger' | 'danger solid'; size: '' | 'small'. Other keys are attributes. */
  button({ label, icon: ic = null, variant = '', size = '', cls = '', pressed = null, onClick, ...attrs } = {}) {
    return h('button', { type: 'button', class: cx('btn', variant, size, cls), onclick: onClick, 'aria-pressed': pressed == null ? null : String(pressed), ...attrs },
      ic ? icon(ic) : null, ic && label != null ? h('span', { class: 'lbl' }, label) : label);
  },
  /** Icon-only Button: always labelled (title + aria-label). stop: the click doesn't reach the row behind it. */
  iconButton(name, label, onClick, { size = '', cls = '', stop = false, ...attrs } = {}) {
    return h('button', { type: 'button', class: cx('btn icon', size, cls), title: label, 'aria-label': label,
      onclick: (e) => { if (stop) e.stopPropagation(); if (onClick) onClick(e); }, ...attrs }, icon(name));
  },
  /** Input. size 'small'; bare (inside bars, tables, pickers); code (mono); num (numbers); asTitle (the request name). `title` is the tooltip. */
  input({ type = 'text', size = '', bare = false, code = false, num = false, asTitle = false, cls = '', onInput, ...attrs } = {}) {
    return h('input', { type, class: cx(size, bare && 'bare', code && 'code', num && 'num', asTitle && 'title', cls) || null, oninput: onInput, ...attrs });
  },
  /** Select. options: [value, label, attrs?] entries, or { group, options } for an optgroup. */
  select(options, { value = null, size = '', bare = false, cls = '', onChange, ...attrs } = {}) {
    const opt = ([v, l, a = {}]) => h('option', { value: v, ...(value != null && String(v) === String(value) ? { selected: true } : {}), ...a }, l);
    const sel = h('select', { class: cx(size, bare && 'bare', cls) || null, onchange: onChange, ...attrs },
      ...options.map((o) => (o && o.group ? h('optgroup', { label: o.group }, ...o.options.map(opt)) : opt(o))));
    if (value != null) sel.value = String(value);
    return sel;
  },
  /** Textarea. code (monospace), prose (documentation), short (three lines). */
  textarea({ code = false, prose = false, short = false, cls = '', onInput, ...attrs } = {}) {
    return h('textarea', { class: cx(code && 'code', prose && 'prose', short && 'short', cls) || null, spellcheck: code ? 'false' : null, oninput: onInput, ...attrs });
  },
  /** Field: a label above a control, an optional hint below. */
  field(label, control, { hint = null, narrow = false, grow = false, cls = '' } = {}) {
    return h('div', { class: cx('field', narrow && 'narrow', grow && 'grow', cls) }, label != null ? h('label', null, label) : null, control, hint ? ui.hint(hint) : null);
  },
  /** Colour swatches (Field type), drawn into root: options [key, colour], plus a custom colour input. */
  swatches(root, options, value, onPick, { customValue = '#4f46e5', onCustom } = {}) {
    const custom = h('input', { type: 'color', value: customValue, 'aria-label': 'Custom accent colour', title: 'Custom colour', oninput: (e) => onCustom(e.target.value) });
    root.replaceChildren(...options.map(([k, colour]) => h('button', {
      type: 'button', class: cx('swatch', value === k && 'on'), role: 'radio', 'aria-checked': String(value === k), 'aria-label': k, title: k,
      style: `--sw: ${colour}`, onclick: () => onPick(k),
    })), h('label', { class: cx('swatch custom', value === 'custom' && 'on'), title: 'Custom colour' }, custom));
    return root;
  },
  /** An input with an icon button inside it (show / hide a secret, copy a value). */
  secretField(input, button) { button.classList.add('small'); return h('div', { class: 'secret-field' }, input, button); }, // inside a field: the small icon button
  /** Check: checkbox, label, optional explanation. The checkbox is .input. */
  check({ label, help = null, checked = false, cls = '', onChange, ...attrs } = {}) {
    const box = h('input', { type: 'checkbox', ...(checked ? { checked: true } : {}), onchange: onChange, ...attrs });
    const el = h('label', { class: cx('check', cls) }, box, h('span', null, label, help ? h('small', null, help) : null));
    el.input = box;
    return el;
  },
  /** ListLabel: the heading of a group of rows (and how many), in a list that is grouped by state instead of badged row by row. */
  listLabel(text, count = null) { return h('div', { class: 'list-label' }, h('span', null, text), count == null ? null : h('span', { class: 'count' }, String(count))); },
  /** Setting group: a titled box of setting rows (Settings). rows: settingRow()s and check()s (a check becomes a row with its box at the right). */
  settingGroup(title, rows, attrs = {}) {
    return h('section', { class: 'set-group', ...attrs }, h('strong', { class: 'set-title' }, title), h('div', { class: 'set-rows' }, ...[rows].flat().filter(Boolean)));
  },
  /** Setting row: the setting's name (and one line about it) on the left, its control on the right. stack: the control takes a line of its own (a slider). */
  settingRow(label, control, { hint = null, stack = false, cls = '', ...attrs } = {}) {
    return h('div', { class: cx('set-row', stack && 'stack', cls), ...attrs }, h('div', { class: 'set-label' }, h('span', null, label), hint ? h('small', null, hint) : null),
      h('div', { class: 'set-control' }, ...[control].flat().filter(Boolean)));
  },
  /** Segmented choice (radio group). options: [key, label, attrs?] entries. */
  seg(options, value, onChange, { label = '', block = false, cls = '', into = null } = {}) {
    const root = into || h('div', { class: cx('seg', block && 'block', cls), role: 'radiogroup', 'aria-label': label || null });
    if (into) into.replaceChildren();
    for (const [k, l, a = {}] of options) {
      root.append(h('button', { type: 'button', class: cx('seg-btn', k === value && 'on'), role: 'radio', 'aria-checked': String(k === value), 'data-key': k, ...a,
        onclick: () => { $$('.seg-btn', root).forEach((b) => { const on = b.dataset.key === k; b.classList.toggle('on', on); b.setAttribute('aria-checked', String(on)); }); onChange(k); } }, l));
    }
    return root;
  },
  /** Segmented tabs (role tab) switching the panes that follow them. defs: { key, label, content }. */
  tabs(defs, onChange, { cls = '', underline = false } = {}) {
    const bar = h('div', { class: cx('seg', cls), role: 'tablist' });
    const panes = defs.map((d) => h('div', { 'data-pane': d.key, hidden: d !== defs[0] }, d.content));
    defs.forEach((d, i) => bar.append(h('button', {
      type: 'button', class: cx(underline ? 'tab' : 'seg-btn', i === 0 && 'on'), role: 'tab', 'aria-selected': String(i === 0),
      onclick: (e) => {
        $$('[role="tab"]', bar).forEach((b) => { const on = b === e.currentTarget; b.classList.toggle('on', on); b.setAttribute('aria-selected', String(on)); });
        panes.forEach((p) => { p.hidden = p.dataset.pane !== d.key; if (!p.hidden) refreshEditors(p); });
        if (onChange) onChange(d.key);
      },
    }, d.label)));
    return [bar, ...panes];
  },
  pill(text, tone = '', attrs = {}) { return h('span', { class: cx('pill', toneOf(tone)), ...attrs }, text); },
  /** State: a row's status when it is the exception (a dot and a word). tone 'muted': plain grey words, no dot. In a repeated row use this, never a Badge. */
  state(text, tone = '', attrs = {}) { return h('span', { class: cx('state', toneOf(tone)), ...attrs }, text); },
  count(text, tone = '') { return h('span', { class: cx('count', toneOf(tone)) }, text); },
  /** FileRow (Changes): a checkbox, the file's name and path, its kind letter; clicking the row shows its changes. */
  fileRow({ checked = false, on = false, letter, tone = '', label, sub = '', title = '', onCheck, onClick }) {
    const box = h('input', { type: 'checkbox', ...(checked ? { checked: true } : {}), 'aria-label': `Include ${label}`, onclick: (e) => e.stopPropagation(), onchange: (e) => onCheck(e.target.checked) });
    return h('div', { class: cx('chg-row', on && 'on'), role: 'listitem', tabindex: '0', title, 'aria-current': on ? 'true' : null, onclick: onClick, onkeydown: (e) => { if (e.key === 'Enter') onClick(); } },
      box, h('span', { class: 'chg-name' }, h('span', null, label), sub && sub !== label ? h('span', { class: 'chg-path' }, sub) : null), h('span', { class: cx('chg-kind', toneOf(tone)) }, letter));
  },
  /** HTTP status, coloured by class (2xx…5xx), or 'err' when there was no response. */
  status(code, { small = false, label = null, ...attrs } = {}) {
    return h('span', { class: cx('status-code', code ? `s${String(code)[0]}` : 'err', small && 'small'), ...attrs }, label ?? (code ? String(code) : 'Error'));
  },
  method(m) { return h('span', { class: `mtag ${m}` }, m); },
  /** Dot: tone 'ok' = live / answering / passed, 'warn' = unsaved / running, 'err' = failed / not answering; off keeps its place but hides it. */
  dot({ tone = '', off = false, label = null, ...attrs } = {}) {
    return h('span', { class: cx('dot', toneOf(tone), off && 'off'), role: label ? 'img' : null, 'aria-label': label, title: label, ...attrs });
  },
  /** Dots: a strip of results, oldest to newest. items: [{ tone, label }]. */
  dots(items, { label = '' } = {}) { return h('span', { class: 'dots', role: 'img', 'aria-label': label || null }, ...items.map((x) => ui.dot({ tone: x.tone, label: x.label }))); },
  hint(text, { oneLine = false, ...attrs } = {}) { return h('p', { class: cx('hint', oneLine && 'one-line'), ...attrs }, text); },
  /** A long path on one line, cut at its start (its end tells it apart); the whole path in the tooltip. */
  path(text) { return h('p', { class: 'hint path', title: text }, h('bdi', null, text)); },
  note(text, tone = '') { return h('p', { class: cx('note', toneOf(tone)) }, text); },
  kbd(text) { return h('kbd', null, text); },
  /** Toolbar: controls on the left, actions (small, ghost) right-aligned. */
  toolbar(left = [], right = [], { cls = '', ...attrs } = {}) {
    return h('div', { class: cx('pane-tools', cls), ...attrs }, ...left, right.length ? h('div', { class: 'tool-group' }, ...right) : null);
  },
  /** ActionRow: buttons inside content (forms, empty states). */
  actions(...btns) { return h('div', { class: 'actions' }, ...btns); },
  /** Section heading inside a pane: label, optional summary, optional trailing control. */
  sectionHead(label, summary = null, trailing = null) {
    return h('div', { class: 'section-head' }, h('span', { class: 'label' }, label), summary != null ? h('span', { class: 'hint' }, summary) : null, trailing);
  },
  /** Meta: a line of inline facts; values are ui.value(). */
  meta(items, attrs = {}) { return h('div', { class: 'meta', ...attrs }, ...items); },
  value(text, tone = '') { return h('b', { class: toneOf(tone) || null }, text); },
  /** Result row (tests, diff changes, runner failures): pill, name, detail. */
  result(tone, pillText, name, msg = null, { compact = false } = {}) {
    return h('div', { class: cx('test-row', compact && 'compact') }, ui.pill(pillText, tone), h('div', null, h('div', null, name), msg != null && msg !== '' ? h('div', { class: 'msg' }, msg) : null));
  },
  logLine(src, text, tone = '', srcAttrs = {}) { return h('div', { class: cx('line', toneOf(tone)) }, h('span', { class: 'src', ...srcAttrs }, src), text); },
  empty(...kids) { return h('div', { class: 'empty-state' }, ...kids); },
  /** EmptyState that owns a whole pane: centred icon, title, one line of text, optional shortcuts [[keys], label], example and actions. */
  emptyPane({ icon: ic = null, title, text = null, shortcuts = [], example = null, actions = [] }) {
    return h('div', { class: 'empty-state fill' },
      ic ? icon(ic) : null,
      h('strong', null, title),
      text ? h('p', null, text) : null,
      shortcuts.length ? h('dl', { class: 'keys' }, ...shortcuts.flatMap(([keys, label]) => [h('dt', null, ...keys.map((k) => ui.kbd(k))), h('dd', null, label)])) : null,
      example ? h('pre', { class: 'code-block' }, example) : null,
      actions.length ? ui.actions(...actions) : null);
  },
  progress(tone = '') { return h('div', { class: cx('bar', toneOf(tone)) }, h('div', { style: 'width:0%' })); },
  /** Progress .split: shares side by side in their tones, e.g. [['ok', 0.5], ['live', 0.25]] (passed, running). */
  splitBar(parts) { return h('div', { class: 'bar split' }, ...parts.filter(([, f]) => f > 0).map(([tone, f]) => h('div', { class: toneOf(tone) || null, style: `width:${Math.min(100, f * 100)}%` }))); },
  /** Chip: a compact labelled control in a pill (a run's options): its label, then a .bare select or input, optional trailing button. */
  chip(label, control, trailing = null, dot = null) { control.classList.add('bare'); return h('label', { class: 'chip' }, dot, label ? h('span', { class: 'chip-label' }, label) : null, control, trailing); },
  /** Card: one thing at a glance. head: [title, badge?, dot?]; then the body nodes; actions (buttons) last. */
  /** Card: tone = the last result (a stripe on top); ring or dot trails the head. */
  /** A Card that is one action (the welcome screen): an icon, a title, one line. Other keys are attributes. */
  actionCard({ icon: ic, title, text, ...attrs }) {
    return h('button', { type: 'button', class: 'card action', ...attrs }, h('span', { class: 'card-ico' }, icon(ic)), h('strong', null, title), h('span', { class: 'hint' }, text));
  },
  card({ title, badge = null, dot = null, ring = null, tone = '', body = [], actions = [], ...attrs }) {
    return h('section', { class: cx('card', toneOf(tone)), ...attrs }, h('div', { class: 'card-head' }, h('strong', { title }, title), badge, dot || ring), ...body,
      actions.length ? ui.actions(...actions) : null);
  },
  /** Chart: bars oldest to newest. bars: [{ value 0..1, tone, title, on }] (on: the latest). small: a run trend inside a Card. */
  chart(bars, { label = '', small = false } = {}) {
    return h('div', { class: cx('chart', small && 'small'), role: 'img', 'aria-label': label || null },
      ...bars.map((b) => h('div', { class: cx(toneOf(b.tone), b.on && 'on') || null, style: `height:${Math.max(0, Math.min(1, b.value)) * 100}%`, title: b.title || null })));
  },
  /** Ring: a share (0..1) as a circle, e.g. a pass rate; the percentage in the middle (text: false leaves it out). */
  ring(share, { tone = '', label = '', large = false, text = true } = {}) {
    const f = Math.max(0, Math.min(1, Number(share) || 0)), c = 2 * Math.PI * 15.5;
    const el = h('span', { class: cx('ring', toneOf(tone), large && 'large'), role: 'img', 'aria-label': label || `${Math.round(f * 100)}%`, title: label || null });
    el.innerHTML = `<svg viewBox="0 0 36 36" aria-hidden="true"><circle class="track" cx="18" cy="18" r="15.5"/><circle class="arc" cx="18" cy="18" r="15.5" stroke-dasharray="${(f * c).toFixed(2)} ${c.toFixed(2)}"/></svg>`;
    if (text) el.append(h('b', null, `${Math.round(f * 100)}%`));
    return el;
  },
  /** Stat: a tile with a small-caps label, a big value (tone) and one line of context; ring before it. */
  stat({ label, value, sub = '', tone = '', ring = null, subTone = '' }) {
    return h('div', { class: 'stat' }, ring, h('div', { class: 'stat-body' }, h('span', { class: 'stat-label' }, label),
      h('span', { class: cx('stat-value', toneOf(tone)) }, ...(Array.isArray(value) ? value : [String(value)])), sub ? h('span', { class: cx('stat-sub', toneOf(subTone)) }, sub) : null));
  },
  stats(...tiles) { return h('div', { class: 'stats' }, ...tiles.flat().filter(Boolean)); },
  /** Plot: an area chart of shares (0..1) oldest to newest: a smooth line over a soft fill, gridlines at 0/50/100%,
   *  a point per value (failures stand out). points: [{ value, tone, title }]; xLabels: [first, last]. */
  area(points, { label = '', tone = '', xLabels = [], fill: withFill = true } = {}) {
    const W = 720, H = 210, L = 40, Rt = 12, T = 14, B = 28, n = points.length;
    const x = (i) => L + (W - L - Rt) * (n === 1 ? 0.5 : i / (n - 1)), y = (v) => T + (H - T - B) * (1 - Math.max(0, Math.min(1, v)));
    const pts = points.map((p, i) => [x(i), y(p.value)]);
    const d = smoothPath(pts, T, H - B), gid = `pg${uid().replace(/\W/g, '').slice(0, 10)}`;
    const grid = [0, 0.5, 1].map((v) => `<line class="gridline" x1="${L}" x2="${W - Rt}" y1="${y(v)}" y2="${y(v)}"/><text class="axis" x="${L - 10}" y="${y(v) + 4}" text-anchor="end" font-size="11">${Math.round(v * 100)}%</text>`).join('');
    const xs = xLabels.length ? `<text class="axis" x="${L}" y="${H - 8}" font-size="11">${xmlText(xLabels[0])}</text><text class="axis" x="${W - Rt}" y="${H - 8}" text-anchor="end" font-size="11">${xmlText(xLabels[xLabels.length - 1])}</text>` : '';
    const fill = n && withFill ? `<path class="fill" d="${d} L ${pts[n - 1][0]} ${y(0)} L ${pts[0][0]} ${y(0)} Z" fill="url(#${gid})"/>` : '';
    const dots = points.map((p, i) => `<circle class="pt ${toneOf(p.tone) || ''}" cx="${pts[i][0]}" cy="${pts[i][1]}" r="${p.tone === 'err' || p.tone === 'warn' ? 4.5 : 3.2}"><title>${xmlText(p.title || '')}</title></circle>`).join('');
    const el = h('div', { role: 'img', 'aria-label': label || null });
    keepTextSize(el, W);
    el.innerHTML = `<svg class="plot ${toneOf(tone) || ''}" viewBox="0 0 ${W} ${H}"><defs><linearGradient id="${gid}" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="currentColor" stop-opacity=".34"/><stop offset="1" stop-color="currentColor" stop-opacity="0"/></linearGradient></defs>${grid}${xs}${fill}<path class="line" d="${d}"/>${dots}</svg>`;
    return el;
  },
  /** Plot .spark: a small area trend for a table row; failures marked, the latest dotted. */
  spark(points, { label = '', tone = '' } = {}) {
    const W = 132, H = 34, P = 4, n = points.length;
    const x = (i) => P + (W - 2 * P) * (n === 1 ? 0.5 : i / (n - 1)), y = (v) => P + (H - 2 * P) * (1 - Math.max(0, Math.min(1, v)));
    const pts = points.map((p, i) => [x(i), y(p.value)]);
    const d = smoothPath(pts, P, H - P), gid = `ps${uid().replace(/\W/g, '').slice(0, 10)}`;
    const marks = points.map((p, i) => (p.tone === 'err' || p.tone === 'warn' || i === n - 1 ? `<circle class="pt ${toneOf(p.tone) || ''}" cx="${pts[i][0]}" cy="${pts[i][1]}" r="2.6"><title>${xmlText(p.title || '')}</title></circle>` : '')).join('');
    const el = h('span', { role: 'img', 'aria-label': label || null, title: label || null });
    el.innerHTML = `<svg class="plot spark ${toneOf(tone) || ''}" viewBox="0 0 ${W} ${H}"><defs><linearGradient id="${gid}" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="currentColor" stop-opacity=".28"/><stop offset="1" stop-color="currentColor" stop-opacity="0"/></linearGradient></defs>${n ? `<path class="fill" d="${d} L ${pts[n - 1][0]} ${H - P} L ${pts[0][0]} ${H - P} Z" fill="url(#${gid})"/>` : ''}<path class="line" d="${d}"/>${marks}</svg>`;
    return el;
  },
  /** Donut: shares of a whole. segs: [{ value, tone, label }]; center: the big text, caption under it. Returns [donut, legend]. */
  donut(segs, { center = '', caption = '', label = '' } = {}) {
    const total = segs.reduce((a, s) => a + (s.value || 0), 0), c = 2 * Math.PI * 15.5;
    let at = 0;
    const arcs = segs.filter((s) => s.value > 0).map((s) => {
      const len = (s.value / total) * c, gap = segs.filter((q) => q.value > 0).length > 1 ? 0.8 : 0;
      const arc = `<circle class="seg ${toneOf(s.tone) || ''}" cx="18" cy="18" r="15.5" stroke-dasharray="${Math.max(0, len - gap).toFixed(2)} ${(c - len + gap).toFixed(2)}" stroke-dashoffset="${(-at).toFixed(2)}"/>`;
      at += len;
      return arc;
    }).join('');
    const el = h('span', { class: 'donut', role: 'img', 'aria-label': label || null });
    el.innerHTML = `<svg viewBox="0 0 36 36" aria-hidden="true">${total ? arcs : '<circle class="seg" cx="18" cy="18" r="15.5"/>'}</svg>`;
    el.append(h('b', null, center, caption ? h('small', null, caption) : null));
    const legend = h('div', { class: 'legend' }, ...segs.map((s) => h('div', { class: 'legend-item' }, ui.dot({ tone: s.tone }), s.label, h('b', null, String(s.value)))));
    return [el, legend];
  },
  /** Panel: a titled box for a chart. flush: a list (panelRow) or table edge to edge; trailing: controls on the right of the head; foot: one muted line at its bottom. */
  panel({ title, sub = '', body = [], flush = false, trailing = null, badge = null, foot = null }) {
    return h('section', { class: cx('panel', flush && 'flush') }, h('div', { class: 'panel-head' }, h('strong', null, title), badge, sub ? h('span', null, sub) : null,
      trailing ? h('div', { class: 'panel-trail' }, ...[trailing].flat().filter(Boolean)) : null), h('div', { class: 'panel-body' }, ...[body].flat().filter(Boolean)),
    foot ? h('p', { class: 'panel-foot' }, foot) : null);
  },
  panels(...p) { return h('div', { class: 'panels' }, ...p.flat().filter(Boolean)); },
  /** Two equal Panels side by side (one column when narrow). */
  panelsEven(...p) { return h('div', { class: 'panels even' }, ...p.flat().filter(Boolean)); },
  /** A section page's two columns: a narrow one of lists to pick from (left: Panels, stacked), and what was picked (detail). */
  panelsSplit(left, detail) { return h('div', { class: 'panels detail' }, h('div', { class: 'panel-col' }, ...[left].flat().filter(Boolean)), detail); },
  /** A row of a list inside a flush Panel: a Badge, a title and one line, an action. lead: a node before the text (a method tag).
   *  onClick: the row can be picked (on: it is the one picked; on: null for a row that opens something). tagEnd: the Badge after the text. note: plain muted words at the end, for a state
   *  that needs no attention (a Badge is for the ones that do). */
  panelRow({ tag, tone = 'muted', title, text = '', action = null, lead = null, on = false, onClick = null, tagEnd = false, note = '', ...attrs }) {
    const pick = onClick ? { role: 'button', tabindex: '0', 'aria-pressed': on == null ? null : String(!!on), onclick: onClick, onkeydown: (e) => { if (e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); onClick(e); } } } : {};
    const badge = tag ? ui.state(tag, tone) : null;
    return h('div', { class: cx('panel-row', onClick && 'pick', on && 'on'), ...pick, ...attrs }, lead, h('div', { class: 'panel-row-text' }, h('strong', null, title), text ? h('span', { class: 'hint' }, text) : null),
      note ? h('span', { class: 'hint' }, note) : null, badge, action, onClick && on == null ? icon('chevron') : null); // a row that opens something ends in a chevron // the State after the text: every title starts at one edge
  },
  /** PageHead: a screen's big title, badges beside it, one line of context, its actions on the right. back: a Button before the title row. */
  pageHead({ title, sub = '', badges = [], actions = [], back = null }) {
    return h('div', { class: 'page-head' }, h('div', { class: 'page-head-text' }, h('div', { class: 'page-title-row' }, back, h('h1', { class: 'page-title' }, title), ...[badges].flat().filter(Boolean)),
      sub ? h('div', { class: 'page-sub' }, sub) : null), actions.length ? h('div', { class: 'page-actions' }, ...actions.filter(Boolean)) : null);
  },
  /** Timeline: a run's steps. tlGroup: a test's heading (status in a tone); tlStep: mark (ok err warn now todo), text, time; action: the step's own Button, under its line. */
  timeline(attrs = {}) { return h('div', { class: 'timeline', ...attrs }); },
  /** Steps: a setup's steps in order (tlStep marks: ok = done, now = the current one, todo = to come); the current step carries its button. */
  steps(...kids) { return h('div', { class: 'timeline steps' }, ...kids.flat().filter(Boolean)); },
  tlGroup(name, status = '', tone = '') { return h('div', { class: 'tl-group' }, h('span', null, name), status ? h('span', { class: toneOf(tone) || (tone === 'now' ? 'now' : null) }, `· ${status}`) : null); },
  tlStep({ mark = 'ok', text, sub = '', time = '', tone = '', action = null }) {
    const glyph = { ok: 'tick', err: 'x', warn: 'alert', now: 'play' }[mark];
    return h('div', { class: 'tl-step' }, h('span', { class: cx('tl-mark', mark !== 'todo' && mark) }, glyph ? icon(glyph) : null),
      h('div', { class: cx('tl-text', tone === 'muted' && 'muted', tone === 'err' && 'err') }, text, sub ? h('div', { class: 'tl-sub' }, sub) : null, action ? h('div', { class: 'tl-act' }, action) : null), time ? h('span', { class: 'tl-time' }, time) : null);
  },
  /** BrowserFrame: the live browser of a UI test. url: the address bar's text; view: the page (an img.preview or an EmptyState). */
  browserFrame({ url = '', badge = null, view = [], foot = [] }) {
    return h('section', { class: 'browser' },
      h('div', { class: 'browser-bar' }, h('span', { class: 'browser-dots', 'aria-hidden': 'true' }, h('i'), h('i'), h('i')), h('div', { class: 'browser-url', title: url || null }, url), badge),
      h('div', { class: 'browser-view' }, ...[view].flat().filter(Boolean)), h('div', { class: 'browser-foot' }, ...[foot].flat().filter(Boolean)));
  },
};

/** An SVG drawn in a viewBox scales its text with it: set the labels' size so they render at 11px at any width. */
function keepTextSize(el, viewW) {
  if (typeof ResizeObserver === 'undefined') return;
  new ResizeObserver(() => {
    const w = el.clientWidth;
    if (!w) return;
    for (const t of el.querySelectorAll('text.axis')) t.setAttribute('font-size', String(Math.round((11 * viewW) / w * 10) / 10));
  }).observe(el);
}

/** Toast (DESIGN.md §3): a short message with its tone. ok = done, warn = needs you, err = failed, muted = for information. */
export function toast(msg, tone = 'ok') {
  const t = $('#toast');
  const tn = ['ok', 'warn', 'err', 'muted'].includes(tone) ? tone : 'ok';
  t.className = `toast ${tn}`;
  t.replaceChildren(icon({ ok: 'check', warn: 'alert', err: 'alert', muted: 'info' }[tn]), h('span', null, msg));
  t.setAttribute('role', tn === 'err' ? 'alert' : 'status');
  requestAnimationFrame(() => t.classList.add('show'));
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.remove('show'), tn === 'err' || tn === 'warn' ? 6000 : 2600); // problems stay long enough to read
}
