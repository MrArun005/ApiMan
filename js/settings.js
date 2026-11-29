// Settings and cookies dialogs.
import { $, h } from './dom.js';
import { toast, ui } from './ui.js';
import { DEFAULT_SETTINGS, backend, ls, saveSettings, state } from './state.js';
import {
  ACCENTS, CODE_FONTS, DENSITY, UI_FONTS, applyAppearance, applyTheme, clampNum, effectiveTheme
} from './appearance.js';
import { api } from './storage.js';
import { changeDataFolder } from './folder.js';
import { renderSidebar } from './sidebar.js';
import { ask, closeDialog, dlgTabs, openDialog } from './dialog.js';
import { fmtWhen } from './automation.js';
import { initResizers } from './resizers.js';
import { getGitLayout, gitLayoutAvailable, setGitLayout } from './git-layout.js';
import { networkPane } from './network-ui.js';
import { openAi } from './ai-ui.js';

// ---------- cookies (local mode): the data folder's jar ----------
export async function openCookies() {
  const box = h('div');
  const draw = async () => {
    let list;
    try { list = await api('GET', '/api/cookies'); } catch (e) { box.replaceChildren(ui.note(e.message, 'err')); return; }
    const del = (q, what) => api('DELETE', `/api/cookies${q}`).then(() => { toast(`Deleted ${what}`, 'muted'); draw(); }, (e) => toast(e.message, 'err'));
    const domains = [...new Set(list.map((c) => c.domain))].sort();
    box.replaceChildren(list.length ? h('table', { class: 'grid boxed' },
      h('thead', null, h('tr', null, h('th', null, 'Name'), h('th', null, 'Value'), h('th', { class: 'desktop-only' }, 'Domain'), h('th', { class: 'desktop-only' }, 'Path'), h('th', { class: 'desktop-only' }, 'Expires'), h('th', { class: 'tight' }, ''))),
      h('tbody', null, ...domains.flatMap((d) => list.filter((c) => c.domain === d).map((c) => h('tr', null,
        h('td', null, c.name), h('td', { class: 'mono clip', title: c.value }, c.value),
        h('td', { class: 'desktop-only' }, c.domain), h('td', { class: 'desktop-only' }, c.path),
        h('td', { class: 'desktop-only' }, c.expires ? fmtWhen(c.expires) : 'Session'),
        h('td', { class: 'tight' }, ui.iconButton('trash', `Delete cookie ${c.name}`, () => del(`?${new URLSearchParams({ domain: c.domain, path: c.path, name: c.name })}`, c.name), { size: 'small' })))))))
      : ui.emptyPane({ title: 'No cookies', text: 'Cookies that responses set show here, by site.' }));
  };
  const domainIn = ui.input({ placeholder: 'api.example.com', spellcheck: 'false' });
  const nameIn = ui.input({ placeholder: 'session', spellcheck: 'false' });
  const valueIn = ui.input({ code: true, placeholder: 'value', spellcheck: 'false' });
  await draw();
  openDialog({
    title: 'Cookies', wide: true, cancel: 'Close',
    body: [ui.hint('Kept in the data folder and sent with requests to the matching site. Turn them off in Settings → Requests.'), box,
      ui.sectionHead('Add a cookie', null, null), h('div', { class: 'grid-3' }, ui.field('Domain', domainIn), ui.field('Name', nameIn), ui.field('Value', valueIn))],
    buttons: [
      { label: 'Delete all', danger: true, left: true, onClick: async () => { if (await ask({ title: 'Delete every cookie?', message: 'Logins that use a session cookie will need to sign in again.', ok: 'Delete all', danger: true })) { await api('DELETE', '/api/cookies'); toast('Cookies deleted', 'muted'); } openCookies(); return true; } },
      { label: 'Add', primary: true, onClick: async () => {
        await api('PUT', '/api/cookies', { domain: domainIn.value.trim(), name: nameIn.value.trim(), value: valueIn.value, path: '/' });
        nameIn.value = ''; valueIn.value = ''; toast('Cookie added', 'ok'); await draw(); return false;
      } },
    ],
  });
}

// ---------- settings ----------
export function openSettings(initial = null, layoutSnap = null) {
  const s = state.settings;
  const snap = layoutSnap || initResizers.snapshot(); // panel sizes when Settings opened: Cancel goes back to these
  const draft = { ...s, ...(initial || {}) };
  let saved = false, reopening = false;
  let syncSizesRef = null;
  const preview = () => { applyAppearance(draft); requestAnimationFrame(() => requestAnimationFrame(() => syncSizesRef && syncSizesRef())); };
  const seg = (key, options, label) => ui.seg(options, draft[key], (v) => { draft[key] = v; if (key === 'theme') previewTheme(); else preview(); }, { label });
  const previewTheme = () => {
    if (draft.theme === 'light' || draft.theme === 'dark') document.documentElement.dataset.theme = draft.theme;
    else delete document.documentElement.dataset.theme;
    drawSwatches();
    preview();
  };
  // Every size is a slider AND an exact number field, kept in sync.
  const slider = (key, min, max, step, unit, label, scale = 1) => {
    const shown = (v) => String(Math.round(v * scale * 100) / 100);
    const num = ui.input({ type: 'number', size: 'small', num: true, min: String(min * scale), max: String(max * scale), step: String(step * scale), value: shown(draft[key]), 'aria-label': `${label} (${unit})` });
    const range = ui.input({ type: 'range', min: String(min), max: String(max), step: String(step), value: String(draft[key]), 'aria-label': label });
    range.addEventListener('input', () => { draft[key] = Number(range.value); num.value = shown(draft[key]); preview(); });
    num.addEventListener('change', () => { draft[key] = clampNum(Number(num.value) / scale, min, max, draft[key]); range.value = String(draft[key]); num.value = shown(draft[key]); preview(); });
    return h('div', { class: 'field' }, h('span', { class: 'label' }, label), h('div', { class: 'slider-row' }, range, num, h('span', { class: 'unit' }, unit)));
  };
  const select = (key, options, label) => ui.field(label, ui.select(Object.entries(options).map(([v, [l]]) => [v, l]), { value: draft[key], onChange: (e) => { draft[key] = e.target.value; preview(); } }));
  if (draft.densityScale == null) draft.densityScale = DENSITY[draft.density] || 1;
  if (initial) setTimeout(() => { if (initial.theme === 'light' || initial.theme === 'dark') document.documentElement.dataset.theme = initial.theme; else delete document.documentElement.dataset.theme; applyAppearance(draft); }, 0);
  // exact panel sizes (applied immediately, like dragging)
  // Exact sizes, in the unit you prefer (96 px = 1 inch). Every field always shows the size actually rendered.
  let unit = ls.get('apiman:sizeUnit', 'px');
  const PER = { px: 1, in: 96, cm: 96 / 2.54 };
  const show = (px) => (unit === 'px' ? String(Math.round(px)) : String(Math.round((px / PER[unit]) * 100) / 100));
  const sideNum = ui.input({ type: 'number', size: 'small', num: true, step: 'any', 'aria-label': 'Sidebar width' });
  const reqNum = ui.input({ type: 'number', size: 'small', num: true, step: 'any', 'aria-label': 'Request pane size' });
  const splitNum = ui.input({ type: 'number', size: 'small', num: true, min: '15', max: '85', step: '0.5', 'aria-label': 'Request pane share in percent' });
  const unitSel = ui.select([['px', 'px'], ['in', 'in'], ['cm', 'cm']], { value: unit, size: 'small', 'aria-label': 'Size unit' });
  const unitTxt = () => { const el = $('#reqSizeUnit'); if (el) el.textContent = unit; };
  const syncSizes = () => {
    const z = initResizers.sizes();
    sideNum.value = show($('.side').getBoundingClientRect().width || z.side);
    reqNum.value = show(initResizers.paneSize());
    splitNum.value = String(z.split);
    const lbl = $('#reqSizeLabel');
    if (lbl) lbl.textContent = initResizers.isStacked() ? 'Request pane height' : 'Request pane width';
    const auto = $('#autoStackNote');
    if (auto) auto.hidden = document.documentElement.dataset.autoStack !== 'true';
  };
  syncSizesRef = syncSizes;
  sideNum.addEventListener('change', () => { initResizers.setSide(Number(sideNum.value) * PER[unit]); syncSizes(); });
  reqNum.addEventListener('change', () => { initResizers.setSplit(((Number(reqNum.value) * PER[unit]) / initResizers.splitTotal()) * 100); syncSizes(); });
  splitNum.addEventListener('change', () => { initResizers.setSplit(Number(splitNum.value)); syncSizes(); });
  unitSel.addEventListener('change', () => { unit = unitSel.value; ls.set('apiman:sizeUnit', unit); syncSizes(); unitTxt(); });
  setTimeout(syncSizes, 0);
  const swatches = h('div', { class: 'swatches', role: 'radiogroup', 'aria-label': 'Accent colour' });
  const drawSwatches = () => ui.swatches(swatches, Object.entries(ACCENTS).map(([k, [light, darkC]]) => [k, effectiveTheme(draft) === 'dark' ? darkC : light]), draft.accent,
    (k) => { draft.accent = k; drawSwatches(); preview(); },
    { customValue: draft.accentCustom || '#4f46e5', onCustom: (v) => { draft.accent = 'custom'; draft.accentCustom = v; drawSwatches(); preview(); } });
  drawSwatches();
  const timeout = ui.input({ type: 'number', num: true, min: '1', max: '600', value: String(s.timeout) });
  const followCheck = ui.check({ label: 'Follow redirects', help: 'Credentials are never forwarded to a different site, and HTTPS never downgrades to HTTP.', checked: s.followRedirects });
  const maxRedirectsIn = ui.input({ type: 'number', num: true, min: '1', max: '50', value: String(s.maxRedirects || 10), 'aria-label': 'Most redirects to follow' });
  const cookiesCheck = ui.check({ label: 'Keep cookies', help: 'Cookies a response sets are sent with later requests to the same site, like Postman. Stored in the data folder.', checked: s.cookies !== false });
  const histCheck = ui.check({ label: 'Keep request history', help: 'Stored only in this browser. It includes request details as you typed them.', checked: s.history });
  const insecureCheck = ui.check({ label: 'Skip TLS certificate checks', help: ['Last resort for internal servers with self-signed certificates: it lets an attacker on the network read your traffic. Prefer adding its CA in Network.'], checked: s.insecure });
  const wrapCheck = ui.check({ label: 'Wrap long lines (responses and request bodies)', checked: draft.wrap !== false, cls: 'align-end', onChange: (e) => { draft.wrap = e.target.checked; preview(); } });
  const follow = followCheck.input, hist = histCheck.input, insecure = insecureCheck.input;
  // the git layout: a setting kept in the data folder (.apiman/state.json), read from the server when Settings opens
  const gitLayoutCheck = gitLayoutAvailable() ? ui.check({ label: 'New collections and environments use the git layout', help: 'Postman v3 YAML: one file per request, so a change is a small diff in git. Convert existing ones from their ⋯ menu.', checked: false }) : null;
  let gitLayoutWas = null;
  if (gitLayoutCheck) getGitLayout().then((on) => { gitLayoutWas = on; gitLayoutCheck.input.checked = on; }).catch(() => { gitLayoutCheck.input.disabled = true; });

  const appearance = [
    h('div', { class: 'grid-2' },
      h('div', { class: 'field' }, h('span', { class: 'label' }, 'Theme'), seg('theme', [['system', 'Match system'], ['light', 'Light'], ['dark', 'Dark']], 'Theme')),
      h('div', { class: 'field' }, h('span', { class: 'label' }, 'Accent colour'), swatches)),
    h('div', { class: 'grid-2' },
      h('div', { class: 'field' }, h('span', { class: 'label' }, 'Active tab'), seg('tabStyle', [['subtle', 'Subtle'], ['accent', 'Accent tint']], 'Active tab style')),
      h('div', { class: 'field' }, h('span', { class: 'label' }, 'Send button'), seg('sendStyle', [['method', 'Method colour'], ['accent', 'Accent']], 'Send button colour'))),
    h('div', { class: 'grid-2' }, select('uiFont', UI_FONTS, 'Interface font'), select('codeFont', CODE_FONTS, 'Code font')),
    h('div', { class: 'grid-2' },
      slider('textScale', 0.8, 1.5, 0.05, '%', 'Interface text size', 100),
      slider('codeSize', 10, 24, 1, 'px', 'Code and body text size')),
    h('div', { class: 'grid-2' },
      slider('densityScale', 0.75, 1.4, 0.05, '%', 'Density (spacing and control height)', 100),
      slider('lineHeight', 1.3, 1.9, 0.05, '×', 'Code line height')),
    h('div', { class: 'grid-2' },
      h('div', { class: 'field' }, h('span', { class: 'label' }, 'Tab width in editors'), seg('tabSize', [[2, '2 spaces'], [4, '4 spaces'], [8, '8 spaces']], 'Tab width')),
      wrapCheck),
    h('div', { class: 'grid-2 desktop-only' },
      h('div', { class: 'field' }, h('span', { class: 'label' }, 'Request and response'), seg('layout', [['auto', 'Side by side'], ['stacked', 'Stacked']], 'Layout'),
        ui.hint('Stacked automatically right now: side by side, each pane would be too narrow.', { id: 'autoStackNote', hidden: document.documentElement.dataset.autoStack !== 'true' })),
      h('div', { class: 'field' }, h('span', { class: 'label' }, 'Sidebar'), seg('sidePosition', [['left', 'Left'], ['right', 'Right']], 'Sidebar position'))),
    h('div', { class: 'grid-3 desktop-only' },
      h('div', { class: 'field' }, h('span', { class: 'label' }, 'Sidebar width'), h('div', { class: 'slider-row' }, sideNum, unitSel)),
      h('div', { class: 'field' }, h('span', { class: 'label', id: 'reqSizeLabel' }, initResizers.isStacked() ? 'Request pane height' : 'Request pane width'), h('div', { class: 'slider-row' }, reqNum, h('span', { class: 'unit', id: 'reqSizeUnit' }, unit))),
      h('div', { class: 'field' }, h('span', { class: 'label' }, 'Request pane share'), h('div', { class: 'slider-row' }, splitNum, h('span', { class: 'unit' }, '%')))),
    h('div', { class: 'field-row desktop-only' },
      ui.button({ label: 'Reset panel sizes', size: 'small', onClick: () => { initResizers.reset(); syncSizes(); toast('Panel sizes reset'); } }),
      ui.hint('Drag the lines between panels to resize them (sizes show while dragging). Double-click a line to reset it. Cmd/Ctrl+B hides the sidebar.')),
  ];
  const requests = [
    ui.field('Request timeout (seconds)', timeout, { narrow: true }),
    followCheck,
    backend.mode === 'local' ? ui.field('Most redirects to follow', maxRedirectsIn, { narrow: true }) : null,
    backend.mode === 'local' ? h('div', { class: 'field-row' }, cookiesCheck, ui.button({ label: 'Manage cookies…', size: 'small', onClick: () => openCookies() })) : null,
    histCheck,
    backend.mode === 'local' ? insecureCheck
      : ui.hint('Website mode: the browser sends requests, so certificate and CORS rules apply. Run ApiMan locally (python3 server.py) to call any API, including internal ones over VPN.'),
    backend.mode === 'local' ? null : ui.hint($('#dataDir').textContent),
  ];
  const data = backend.mode === 'local' ? [
    ui.sectionHead('Data folder', null, null),
    h('div', { class: 'field-row' }, ui.path(state.dataDir), ui.button({ label: 'Change…', size: 'small', onClick: () => changeDataFolder().catch((e) => toast(e.message, 'err')) })),
    ui.sectionHead('Git layout', null, null),
    gitLayoutCheck,
    ui.sectionHead('AI', 'Claude, Cursor and other AI apps working in ApiMan', null),
    ui.actions(ui.button({ label: 'Connect an AI app…', size: 'small', onClick: () => { openAi('apps'); closeDialog(); } }), ui.button({ label: 'AI models…', variant: 'ghost', size: 'small', onClick: () => { openAi('models'); closeDialog(); } })),
  ] : null;
  openDialog({
    title: 'Settings',
    tall: true, drawer: true, focus: '#dlgBody .dlg-tabs .on',
    body: dlgTabs([{ key: 'appearance', label: 'Appearance', content: appearance }, { key: 'requests', label: 'Requests', content: requests }, backend.mode === 'local' && { key: 'network', label: 'Network', content: networkPane() }, data && { key: 'data', label: 'Data', content: data }].filter(Boolean)),
    onClose: () => { if (!saved && !reopening) { applyTheme(); applyAppearance(); initResizers.restore(snap); } }, // Cancel undoes everything, panel sizes included
    buttons: [
      { label: 'Restore defaults', left: true, onClick: () => {
        // Only the form is reset and previewed; nothing is stored until Save, and Cancel brings everything back.
        const defaults = { ...draft, theme: DEFAULT_SETTINGS.theme, textScale: 1, codeSize: 13, density: 'comfortable', densityScale: 1, layout: 'auto', wrap: true, tabStyle: 'subtle', sendStyle: 'accent',
          lineHeight: 1.6, tabSize: 2, uiFont: 'geist', codeFont: 'geist-mono', accent: 'indigo', sidePosition: 'left', sideHidden: false };
        reopening = true;
        applyAppearance(defaults);                             // defaults first, so minimums use the default text size
        initResizers.setSide(264); initResizers.setSplit(50); // previewed like everything else; Cancel restores
        setTimeout(() => { openSettings(defaults, snap); toast('Defaults loaded. Save to keep them, or Cancel to go back.', 'muted'); }, 0);
        return true;
      } },
      { label: 'Save', primary: true, onClick: () => {
        Object.assign(s, {
          theme: draft.theme, textScale: draft.textScale, codeSize: draft.codeSize, density: draft.density, layout: draft.layout, wrap: draft.wrap,
          densityScale: draft.densityScale, lineHeight: draft.lineHeight, tabSize: Number(draft.tabSize) || 2, uiFont: draft.uiFont, codeFont: draft.codeFont,
          accent: draft.accent, accentCustom: draft.accentCustom, tabStyle: draft.tabStyle, sendStyle: draft.sendStyle, sidePosition: draft.sidePosition, sideHidden: !!draft.sideHidden,
          timeout: Math.max(1, Math.min(600, Number(timeout.value) || 60)),
          followRedirects: follow.checked, history: hist.checked, insecure: backend.mode === 'local' && insecure.checked,
          maxRedirects: Math.max(1, Math.min(50, Math.round(Number(maxRedirectsIn.value)) || 10)), cookies: cookiesCheck.input.checked,
        });
        saved = true;
        if (gitLayoutCheck && gitLayoutWas !== null && gitLayoutCheck.input.checked !== gitLayoutWas) setGitLayout(gitLayoutCheck.input.checked).catch((e) => toast(e.message, 'err'));
        saveSettings();
        applyTheme();
        applyAppearance();
        renderSidebar();
        toast('Settings saved');
        return true;
      } },
    ],
  });
}
