// ApiMan layout check: drives the real app through every width / sidebar / layout / text / density /
// divider combination, the Diff / Tests / Scripts / OAuth surfaces and Automation (dashboard, project, History), and asserts the layout rules a reviewer
// checks by hand (see DESIGN.md). Read-only: it never saves.
//
//   PLAYWRIGHT=/path/to/node_modules/playwright CHROMIUM=/path/to/Chromium node tools/layout-check.mjs
//
// Needs ApiMan running (python3 server.py --port 5577 --no-browser, or set APP). No other server is needed: the large
// JSON response used to test scrolling is generated here and answered by intercepting the page's send (POST /api/send
// in local mode, or the request itself in browser mode). Set BIG_URL to send a real request to your own server instead.
import { createRequire } from 'module';
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT || 'playwright');
const APP = process.env.APP || 'http://127.0.0.1:5577/';
// By default BIG_URL names a host that never resolves (.invalid), so a missed interception fails loudly.
const BIG_URL = process.env.BIG_URL || 'http://layout-check.invalid/big.json';
const FAKE_BIG = !process.env.BIG_URL; // answered below; set BIG_URL to use a real server instead
const ONLY = process.env.ONLY; // e.g. ONLY=1280 to run one width

const WIDTHS = [[1440, 900], [1366, 768], [1280, 800], [1024, 768], [768, 800], [720, 900], [640, 800], [601, 800], [390, 844]].filter(([w]) => !ONLY || String(w) === ONLY);
const SIDES = ['left', 'right'];
const LAYOUTS = ['auto', 'stacked'];
const SCALES = [[1, 1], [0.8, 0.75], [1.5, 1.4], [1.5, 0.75], [0.8, 1.4]]; // [text, density] at the Settings extremes
const SPLITS = ['default', 'Home', 'End'];

// Fail fast and clearly when ApiMan isn't up (rather than a Playwright navigation error).
try {
  await fetch(APP, { signal: AbortSignal.timeout(5000) });
} catch {
  const port = new URL(APP).port || 80;
  console.error(`ApiMan isn't running at ${APP}: start it with python3 server.py --port ${port} --no-browser (or set APP)`);
  process.exit(2);
}

const browser = await chromium.launch(process.env.CHROMIUM ? { executablePath: process.env.CHROMIUM } : {});
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
if (FAKE_BIG) {
  // ~20,000 objects (about 1.5 MB) of JSON, answered in the shape server.py's send() returns.
  const big = JSON.stringify(Array.from({ length: 20000 }, (_, i) => ({ id: i, name: `item ${i}`, tags: ['a', 'b'], nested: { x: i, y: [1, 2, 3] } })));
  const size = Buffer.byteLength(big);
  const headers = [['Content-Type', 'application/json'], ['Content-Length', String(size)]];
  // Local mode: the page asks ApiMan's server to send (POST /api/send), so that call is answered for BIG_URL only.
  await page.route((url) => url.pathname === '/api/send', async (route) => {
    let spec = null;
    try { spec = route.request().postDataJSON(); } catch { /* not JSON: let the server answer */ }
    if (route.request().method() !== 'POST' || !spec || spec.url !== BIG_URL) return route.continue();
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({
      status: 200, reason: 'OK', headers, body: big, bodyBase64: null, binary: false, size, truncated: false,
      timeMs: 12, finalUrl: BIG_URL, redirectStripped: [],
    }) });
  });
  // Browser mode (no ApiMan server): the page fetches BIG_URL itself.
  await page.route(BIG_URL, (route) => route.fulfill({ status: 200, headers: { 'Content-Type': 'application/json', 'Access-Control-Allow-Origin': '*' }, body: big }));
}
const pageErrors = [];
page.on('pageerror', (e) => pageErrors.push(e.message));
await page.goto(APP);
await page.waitForSelector('button.newtab');

// One unsaved scratch tab with a large JSON response (never saved).
await page.click('button.newtab');
await page.fill('#url', BIG_URL);
await page.click('#btnSend');
await page.waitForFunction(() => /\d{3}/.test(document.querySelector('#respStatus').textContent), null, { timeout: 15000 });
await page.waitForTimeout(300);

// Every rule runs in the page and returns a list of failure strings.
const measure = () => page.evaluate(() => {
  const fails = [];
  const vis = (el) => el && el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden';
  const R = (el) => el.getBoundingClientRect();
  const name = (el) => (el.id ? `#${el.id}` : `${el.tagName.toLowerCase()}.${[...el.classList].join('.')}`) + (el.textContent.trim() ? ` "${el.textContent.trim().slice(0, 18)}"` : '');
  const phone = innerWidth <= 600;
  const stacked = document.documentElement.dataset.layout === 'stacked' || document.documentElement.dataset.autoStack === 'true' || innerWidth <= 1180;
  const de = document.documentElement;

  // 1. page never scrolls sideways; desktop never scrolls at all
  if (de.scrollWidth > innerWidth + 1) fails.push(`page scrolls sideways (${de.scrollWidth} > ${innerWidth})`);
  if (!phone && de.scrollHeight > innerHeight + 1) fails.push(`page scrolls vertically (${de.scrollHeight} > ${innerHeight})`);

  // 2. controls are never cut off (text wider than the control, or the control outside the viewport)
  for (const el of document.querySelectorAll('.btn, .tab, .seg-btn, .send, select, .mtag, label, .crumb, h1, h2')) {
    if (!vis(el) || el.matches('.sr-only') || el.closest('.tabstrip, .CodeMirror, dialog:not([open]), [hidden], .side-body, table')) continue;
    const r = R(el);
    if (el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).overflow !== 'visible' && !el.matches('select, .crumb')) fails.push(`text cut in ${name(el)} (${el.scrollWidth}>${el.clientWidth})`);
    if (r.right > innerWidth + 0.5 || r.left < -0.5) fails.push(`${name(el)} outside viewport (${Math.round(r.left)}..${Math.round(r.right)})`);
  }
  // 3. tab groups and segmented controls show every option
  for (const seg of document.querySelectorAll('.seg')) {
    if (!vis(seg) || seg.closest('dialog:not([open])')) continue;
    if (seg.scrollWidth > seg.clientWidth + 1) fails.push(`segmented control clipped ${seg.closest('[id]')?.id || ''} (${seg.scrollWidth}>${seg.clientWidth})`);
  }
  // 4. no overlapping siblings in the bars
  for (const bar of document.querySelectorAll('.top, .titlebar, #reqTabs, #respTabs, #respTools, .pane-tools, .reqbar, .tool-group')) {
    if (!vis(bar)) continue;
    const kids = [...bar.children].filter((k) => vis(k) && R(k).width > 1 && !k.matches('.spacer'));
    for (let i = 0; i < kids.length; i++) for (let j = i + 1; j < kids.length; j++) {
      const a = R(kids[i]), b = R(kids[j]);
      const ox = Math.min(a.right, b.right) - Math.max(a.left, b.left), oy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
      if (ox > 1 && oy > 1) fails.push(`overlap in ${name(bar)}: ${name(kids[i])} / ${name(kids[j])}`);
    }
    // children never spill out of their bar
    const br = R(bar);
    // ...and stay inside its content box: crossing into the padding breaks the alignment with the content below
    const pad = parseFloat(getComputedStyle(bar).paddingRight) || 0;
    const inner = bar.matches('#respTools, .pane-tools') ? [...kids, ...bar.querySelectorAll('.tool-group > *')].filter((k) => vis(k) && R(k).width > 1) : kids;
    for (const k of inner) { const r = R(k); if (r.right > br.right - pad + 1 || r.bottom > br.bottom + 1) fails.push(`${name(k)} spills out of ${name(bar)}`); }
  }
  // 5. side by side: both tab rows share one height, and the maximise buttons sit at the same inset
  if (!stacked && !phone) {
    const a = R(document.querySelector('#reqTabs')).height, b = R(document.querySelector('#respTabs')).height;
    if (Math.abs(a - b) > 0.5) fails.push(`tab rows differ: ${a} vs ${b}`);
  }
  const gaps = ['.req-col', '.resp-col'].map((c) => { const col = document.querySelector(c), m = col && col.querySelector('.pane-max'); return m && vis(m) ? Math.round(R(col).right - R(m).right) : null; }).filter((x) => x != null);
  if (gaps.length === 2 && gaps[0] !== gaps[1]) fails.push(`maximise insets differ: ${gaps.join(' vs ')}`);
  // 6. the response scrolls inside its own panel and keeps a usable height
  const body = document.querySelector('#respBody'), rb = R(body);
  const scroller = body.querySelector('.CodeMirror-scroll') || body;
  if (vis(body)) { // only while the Body tab is showing
    if (!phone && rb.bottom > innerHeight + 1) fails.push(`response body runs past the window (${Math.round(rb.bottom)})`);
    if (phone && rb.height > innerHeight * 0.7 + 2) fails.push(`phone response not capped (${Math.round(rb.height)})`);
    if (scroller.scrollHeight <= scroller.clientHeight && body.scrollHeight <= body.clientHeight) fails.push('large response does not scroll inside its panel');
    if (rb.height < 120) fails.push(`response body only ${Math.round(rb.height)}px tall`);
  }
  // 7. readable text and clickable targets
  // the divider really resizes: a sane range, never inverted
  const sp = document.querySelector('#splitResizer'), mn = +sp.getAttribute('aria-valuemin'), mx = +sp.getAttribute('aria-valuemax');
  if (mn > mx) fails.push(`divider range inverted ${mn}>${mx}`);
  if (!phone && !stacked && innerWidth >= 1280 && parseFloat(getComputedStyle(de).getPropertyValue('--text-scale')) <= 1 && mx - mn < 25) fails.push(`divider range only ${mn}-${mx}%`);
  for (const el of document.querySelectorAll('.btn, .tab, .seg-btn, .rtab, button.x, .pane-max')) {
    if (!vis(el) || el.closest('dialog:not([open]), [hidden]')) continue;
    const r = R(el);
    if (r.height < 23.5) fails.push(`small target ${name(el)} ${Math.round(r.width)}x${Math.round(r.height)}`);
  }
  for (const el of document.querySelectorAll('.app *')) {
    if (!el.childNodes.length || ![...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim()) || !vis(el)) continue;
    const fs = parseFloat(getComputedStyle(el).fontSize);
    if (fs < 9.5) { fails.push(`tiny text ${fs}px in ${name(el)}`); break; }
  }
  // 8. notes, hints, result rows and toasts stay inside their section, and are never cut to a few letters
  for (const el of document.querySelectorAll('.hint, .note, .data-dir, .test-row, .toast.show')) {
    if (!vis(el) || el.closest('dialog:not([open]), [hidden], .CodeMirror')) continue;
    const box = el.matches('.toast') ? (phone ? null : document.querySelector('.work')) // toasts sit over the work area
      : el.closest('.pane, .side, dialog[open], #welcomeInner');
    if (box && vis(box)) { const r = R(el), b = R(box); if (r.right > b.right + 1 || r.left < b.left - 1) fails.push(`${name(el)} spills out of ${name(box)}`); }
    if (getComputedStyle(el).textOverflow === 'ellipsis' && el.scrollWidth > el.clientWidth + 1) fails.push(`note cut short: ${name(el)}`);
  }
  // 9. one primary action in view per surface (the top dialog if one is open, else the work area)
  {
    const open = [...document.querySelectorAll('dialog[open]')].pop();
    const surface = open || document.querySelector('.work');
    const prim = surface ? [...surface.querySelectorAll('.btn.primary, .send')].filter((el) => vis(el) && (open ? el.closest('dialog') === open : true)) : [];
    if (prim.length > 1) fails.push(`more than one primary action in view: ${prim.map((el) => `"${el.textContent.trim().slice(0, 16)}"`).join(', ')}`);
  }
  return fails;
});

// The app's state and functions come from its own modules, imported in the page: the same instances the app uses.
const apply = (side, layout, [text, density]) => page.evaluate(async ([side, layout, text, density]) => {
  const { state } = await import(new URL('js/state.js', location.href).href), { applyAppearance } = await import(new URL('js/appearance.js', location.href).href);
  Object.assign(state.settings, { sidePosition: side, layout, textScale: text, densityScale: density, theme: 'dark' });
  applyAppearance(state.settings);
}, [side, layout, text, density]);

// Measure only once the layout has stopped moving (a fixed wait sometimes caught a relayout half done).
const settle = () => page.evaluate(() => new Promise((done) => {
  const snap = () => [...document.querySelectorAll('.side, .main, #reqTabs, #respTabs, .side .seg')].map((e) => { const r = e.getBoundingClientRect(); return `${r.left},${r.width},${e.scrollWidth}`; }).join('|');
  let last = '', same = 0, n = 0;
  const tick = () => { const now = snap(); same = now === last ? same + 1 : 0; last = now; if (same >= 3 || ++n > 60) done(); else requestAnimationFrame(tick); };
  setTimeout(() => requestAnimationFrame(tick), 60);
}));
const results = new Map(); // failure text -> combos
let combos = 0;
for (const [w, h] of WIDTHS) {
  await page.setViewportSize({ width: w, height: h });
  for (const side of SIDES) for (const layout of LAYOUTS) for (const sc of SCALES) for (const split of SPLITS) {
    if (w <= 600 && (layout === 'stacked' || split !== 'default')) continue; // phones are always one column
    await apply(side, layout, sc);
    await page.evaluate(() => document.querySelector('#splitResizer').dispatchEvent(new MouseEvent('dblclick', { bubbles: true })));
    if (split !== 'default') { await page.focus('#splitResizer'); await page.keyboard.press(split); }
    await settle();
    const fails = await measure();
    combos++;
    const tag = `${w} ${side} ${layout} text${sc[0]} dens${sc[1]} ${split}`;
    for (const f of fails) { const key = f.replace(/\d+(\.\d+)?/g, '#'); if (!results.has(key)) results.set(key, { example: f, combos: [] }); results.get(key).combos.push(tag); }
  }
}

// The other surfaces (Diff, Tests, Scripts, the OAuth form) at every width and the extreme text sizes, with a long
// toast showing: the same rules apply. A second send gives Diff something to compare. The scratch tab is never saved.
await page.click('#btnSend');
await page.waitForFunction(() => /\d{3}/.test(document.querySelector('#respStatus').textContent) && !document.querySelector('#respStatus .sending'), null, { timeout: 15000 });
await page.evaluate(async () => { const { cur } = await import(new URL('js/tabs.js', location.href).href), { renderAuth } = await import(new URL('js/editor.js', location.href).href); cur().ed.auth = { type: 'oauth2', grant: 'authorization_code', pkce: true, clientAuth: 'header', headerPrefix: 'Bearer' }; renderAuth(); });
for (const [w, h] of WIDTHS) for (const sc of [[1, 1], [1.5, 1.4]]) for (const [req, resp] of [['auth', 'rdiff'], ['scripts', 'rtests']]) {
  await page.setViewportSize({ width: w, height: h });
  await apply('left', 'auto', sc);
  await page.evaluate(async ([req, resp]) => {
    const { toast } = await import(new URL('js/ui.js', location.href).href);
    document.querySelector('#splitResizer').dispatchEvent(new MouseEvent('dblclick', { bubbles: true }));
    document.querySelector(`#reqTabs [data-tab=${req}]`).click();
    document.querySelector(`#tab-${resp}`).click();
    toast('A long message that has to wrap inside its box instead of running off the side of the window.', 'err');
  }, [req, resp]);
  await settle();
  const fails = await measure();
  combos++;
  const tag = `${w} ${req}+${resp} text${sc[0]} dens${sc[1]}`;
  for (const f of fails) { const key = f.replace(/\d+(\.\d+)?/g, '#'); if (!results.has(key)) results.set(key, { example: f, combos: [] }); results.get(key).combos.push(tag); }
}
await page.evaluate(async () => { const { cur } = await import(new URL('js/tabs.js', location.href).href), { renderAuth } = await import(new URL('js/editor.js', location.href).href); cur().ed.auth = { type: 'inherit' }; renderAuth(); document.querySelector('#reqTabs [data-tab=params]').click(); document.querySelector('#tab-rbody').click(); });

// Settings dialog at every width and the extreme text sizes: nothing cut, nothing overlapping.
for (const [w, h] of WIDTHS) for (const sc of [[1, 1], [1.3, 1.25]]) {
  await page.setViewportSize({ width: w, height: h });
  await apply('left', 'auto', sc);
  await page.click('#btnSettings');
  await page.waitForSelector('#dlg[open]');
  const fails = await page.evaluate(() => {
    const out = [], dlg = document.querySelector('#dlg'), d = dlg.getBoundingClientRect();
    if (d.right > innerWidth + 0.5 || d.bottom > innerHeight + 0.5) out.push('dialog larger than the window');
    for (const row of dlg.querySelectorAll('.slider-row, .field-row, .grid-2, .grid-3, .seg, .dlg-foot, #dlgFoot')) {
      const kids = [...row.children].filter((k) => k.getClientRects().length);
      const rr = row.getBoundingClientRect();
      for (const k of kids) { const r = k.getBoundingClientRect(); if (r.right > rr.right + 1) out.push(`settings: ${k.tagName.toLowerCase()}.${k.className} spills out of ${row.className || row.id}`); }
      for (let i = 0; i < kids.length; i++) for (let j = i + 1; j < kids.length; j++) {
        const a = kids[i].getBoundingClientRect(), b = kids[j].getBoundingClientRect();
        if (Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1) out.push(`settings overlap in ${row.className || row.id}`);
      }
    }
    for (const el of dlg.querySelectorAll('.btn, .seg-btn, label, .label')) if (el.getClientRects().length && el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).overflow !== 'visible') out.push(`settings: text cut in "${el.textContent.trim().slice(0, 20)}"`);
    return out;
  });
  await page.keyboard.press('Escape');
  await page.waitForTimeout(100);
  combos++;
  for (const f of fails) { const key = f; if (!results.has(key)) results.set(key, { example: f, combos: [] }); results.get(key).combos.push(`${w} settings text${sc[0]}`); }
}

// Contrast of every visible text node against its effective background, light and dark, default settings.
const contrast = (theme) => page.evaluate(async (theme) => {
  const { state } = await import(new URL('js/state.js', location.href).href), { applyAppearance } = await import(new URL('js/appearance.js', location.href).href);
  Object.assign(state.settings, { theme, textScale: 1, densityScale: 1, sidePosition: 'left', layout: 'auto' });
  applyAppearance(state.settings);
  document.documentElement.dataset.theme = theme;
  const parse = (c) => { const m = c.match(/[\d.]+/g); return m ? m.map(Number) : [0, 0, 0, 0]; };
  const ctx = document.createElement('canvas').getContext('2d');
  const rgb = (c) => { ctx.fillStyle = '#000'; ctx.fillStyle = c; const s = ctx.fillStyle; if (s.startsWith('#')) return [parseInt(s.slice(1, 3), 16), parseInt(s.slice(3, 5), 16), parseInt(s.slice(5, 7), 16), 1]; const v = parse(s); return [v[0], v[1], v[2], v[3] ?? 1]; };
  const lum = ([r, g, b]) => { const f = (x) => { x /= 255; return x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4; }; return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
  const bgOf = (el) => { for (let e = el; e; e = e.parentElement) { const c = rgb(getComputedStyle(e).backgroundColor); if (c[3] > 0.5) return c; } return rgb(getComputedStyle(document.body).backgroundColor); };
  const out = [];
  for (const el of document.querySelectorAll('body *')) {
    if (!el.getClientRects().length || el.closest('[hidden], dialog:not([open]), [aria-hidden="true"]') || el.matches(':disabled, [aria-disabled="true"]')) continue;
    if (![...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim())) continue;
    const cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || Number(cs.opacity) < 0.5) continue;
    const fg = rgb(cs.color), bg = bgOf(el);
    const a = fg[3] < 1 ? fg.map((v, i) => (i < 3 ? v * fg[3] + bg[i] * (1 - fg[3]) : 1)) : fg;
    const [L1, L2] = [lum(a), lum(bg)].sort((x, y) => y - x);
    const ratio = (L1 + 0.05) / (L2 + 0.05);
    const large = parseFloat(cs.fontSize) >= 18.6 || (parseFloat(cs.fontSize) >= 14 && Number(cs.fontWeight) >= 700);
    if (ratio < (large ? 3 : 4.5)) out.push(`${theme}: contrast ${ratio.toFixed(2)} "${el.textContent.trim().slice(0, 20)}" (${el.className || el.tagName})`);
  }
  return [...new Set(out)].slice(0, 30);
}, theme);
await page.setViewportSize({ width: 1440, height: 900 });
for (const theme of ['light', 'dark']) for (const f of await contrast(theme)) results.set(f, { example: f, combos: ['contrast'] });

// Keyboard focus is always visible: Tab through the first 60 stops and compare focused vs unfocused look.
const focusFails = await page.evaluate(async () => {
  const out = [];
  const stops = [...document.querySelectorAll('a[href], button, input, select, textarea, [tabindex="0"]')].filter((el) => el.getClientRects().length && !el.disabled && !el.closest('[hidden], dialog:not([open])') && getComputedStyle(el).visibility !== 'hidden').slice(0, 80); // visibility:hidden can't take focus
  for (const el of stops) {
    const before = (() => { const c = getComputedStyle(el); return [c.outlineStyle, c.outlineWidth, c.boxShadow, c.borderColor, c.backgroundColor].join('|'); })();
    el.focus({ focusVisible: true });
    const host = el.closest('.reqbar, .search-field') || el; // a field whose frame draws the focus for the input inside it
    const c = getComputedStyle(el), hc = getComputedStyle(host);
    const after = [c.outlineStyle, c.outlineWidth, c.boxShadow, c.borderColor, c.backgroundColor].join('|');
    const ring = (c.outlineStyle !== 'none' && parseFloat(c.outlineWidth) >= 1.5) || hc.boxShadow !== 'none' && host !== el || c.boxShadow !== 'none';
    if (!ring && before === after && !el.closest('.CodeMirror') && !el.matches('.resizer')) /* resizers draw their focus line in ::after */ out.push(`no visible focus on ${el.id ? '#' + el.id : el.tagName.toLowerCase() + '.' + el.className}`);
  }
  return out;
}).catch((e) => [`focus check failed: ${e.message}`]);
for (const f of focusFails) results.set(f, { example: f, combos: ['focus'] });

// Automation (a section of the main window; #automation opens it): the dashboard's tiles, charts (area, donut, sparklines) and project table, the project's tabs and History tables, at
// every width and two text sizes. The server's answers come from tools/automation-fixture.json (two projects, runs with
// 40 tests, a linked project with a long name and path), so no Robot project or run is needed.
{
  const fx = JSON.parse(await (await import('fs/promises')).readFile(new URL('./automation-fixture.json', import.meta.url), 'utf8'));
  const auto = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  auto.on('pageerror', (e) => pageErrors.push(`automation: ${e.message}`));
  await auto.route(/\/api\/robot\//, (route) => {
    const u = new URL(route.request().url()), p = u.pathname;
    const body = p === '/api/robot/projects' ? fx.projects
      : p === '/api/robot/dashboard' ? fx.dashboard
      : p === '/api/robot/apps/check' || p === '/api/robot/apps/scan' ? []
      : p.startsWith('/api/robot/projects/') && !p.endsWith('/file') ? fx.project[decodeURIComponent(p.split('/')[4])] || fx.project['order-tests']
      : p === '/api/robot/runs' ? (fx.runs[u.searchParams.get('project')] || [])
      : null;
    return body ? route.fulfill({ contentType: 'application/json', body: JSON.stringify(body) }) : route.continue();
  });
  // nothing inside the section reaches past it, tables never clip their content, no text cut in a control
  const spill = (view) => auto.evaluate((view) => {
    const out = [], body = document.querySelector('#automationView'), br = body.getBoundingClientRect();
    const seen = (el) => el.getClientRects().length && !el.closest('[hidden]');
    for (const el of body.querySelectorAll('table, .card, .cards, .stat, .panel, .plot, .donut, .ring, .btn, select, input, .seg, .meta, .chart, .preview, .console, .section-head, .pane-tools')) {
      if (!seen(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.right > br.right + 1) out.push(`automation ${view}: ${el.tagName.toLowerCase()}.${String(el.className).split(' ')[0]} reaches past the section`);
    }
    for (const t of body.querySelectorAll('table')) if (seen(t) && t.scrollWidth > t.clientWidth + 1) out.push(`automation ${view}: a table's content is clipped`);
    for (const el of body.querySelectorAll('.btn, .seg-btn, .tab, .pill')) if (seen(el) && el.scrollWidth > el.clientWidth + 1) out.push(`automation ${view}: text cut in "${el.textContent.trim().slice(0, 20)}"`);
    const seg = body.querySelector('.run-tabs');
    if (seg && seen(seg) && seg.scrollWidth > seg.clientWidth + 1) out.push(`automation ${view}: tabs overflow (no More menu)`);
    return out;
  }, view);
  for (const [w, h] of WIDTHS) for (const sc of [1, 1.4]) {
    await auto.setViewportSize({ width: w, height: h });
    await auto.goto('about:blank'); await auto.goto(APP + '#automation'); // a fresh window each time
    await auto.evaluate(async (sc) => { const { state } = await import(new URL('js/state.js', location.href).href), { applyAppearance } = await import(new URL('js/appearance.js', location.href).href); state.settings.textScale = sc; applyAppearance(state.settings); }, sc);
    await auto.waitForSelector('#automationView .stats');
    const tag = `${w} automation text${sc}`;
    const add = (fs) => { combos++; for (const f of fs) { if (!results.has(f)) results.set(f, { example: f, combos: [] }); results.get(f).combos.push(tag); } };
    add(await spill('dashboard'));
    await auto.locator('#automationView tr', { hasText: 'order-tests' }).locator('button', { hasText: 'Open' }).first().click();
    await auto.waitForFunction(() => /tests\)/.test(document.querySelector('#automationView .run-options')?.textContent || ''));
    await auto.waitForTimeout(150);
    add(await spill('project'));
    for (const name of ['History', 'API calls', 'Collection']) {
      const visible = auto.locator('#automationView .run-tabs .tab:visible', { hasText: name });
      if (await visible.count()) await visible.click();
      else { await auto.locator('#automationView .run-tabs-row .seg-more').first().click(); await auto.locator('.popover .mi', { hasText: name }).click(); }
      await auto.waitForTimeout(name === 'History' ? 400 : 150);
      add(await spill(name));
    }
  }
  await auto.close();
}

// The rail's tool sections (Mock servers, Docs, Monitors' first steps): two collections made for the check (one with saved examples and a long
// name, one without), a mock server started and asked a few things, at every width and two text sizes. Both
// collections are removed again at the end.
{
  const tools = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  tools.on('pageerror', (e) => pageErrors.push(`tools: ${e.message}`));
  await tools.goto(APP); await tools.waitForSelector('button.newtab');
  const ids = await tools.evaluate(async () => {
    const { backend } = await import(new URL('js/state.js', location.href).href);
    const ex = (name) => [{ name, code: 200, status: 'OK', header: [{ key: 'Content-Type', value: 'application/json' }], body: '{"ok":true}' }];
    const req = (method, name, path, response = []) => ({ name, request: { method, header: [], url: { raw: `{{baseUrl}}${path}` } }, response });
    const a = await backend.collections.create({ info: { name: 'Layout check: a shop API with quite a long name', schema: 'https://schema.getpostman.com/json/collection/v2.1.0/collection.json' }, item: [
      req('GET', 'List orders', '/orders', ex('200 OK')), req('POST', 'Place an order for a customer with a long name', '/orders', ex('201 Created')),
      req('DELETE', 'Cancel order', '/orders/9'), req('PATCH', 'Update customer', '/customers/7', ex('200 OK'))] });
    const b = await backend.collections.create({ info: { name: 'Layout check: billing', schema: 'https://schema.getpostman.com/json/collection/v2.1.0/collection.json' }, item: [req('POST', 'Create invoice', '/invoices')] });
    return [a, b];
  });
  const spill = (view) => tools.evaluate((view) => {
    const out = [], body = document.querySelector('#sectionView'), br = body.getBoundingClientRect();
    const seen = (el) => el.getClientRects().length && !el.closest('[hidden]');
    for (const el of body.querySelectorAll('table, .panel, .panel-row, .panel-head, .panel-foot, .btn, .pill, .meta, .empty-state, code.inline, .page-head, .preview')) {
      if (!seen(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.right > br.right + 1 || r.left < br.left - 1) out.push(`${view}: ${el.tagName.toLowerCase()}.${String(el.className).split(' ')[0]} reaches past the section`);
      const host = el.closest('.panel');
      if (host && host !== el && (r.right > host.getBoundingClientRect().right + 1 || r.left < host.getBoundingClientRect().left - 1)) out.push(`${view}: ${el.tagName.toLowerCase()}.${String(el.className).split(' ')[0]} "${el.textContent.trim().slice(0, 18)}" reaches past its panel`);
    }
    for (const t of body.querySelectorAll('table')) if (seen(t) && t.scrollWidth > t.clientWidth + 1) out.push(`${view}: a table's content is clipped`);
    for (const el of body.querySelectorAll('.btn, .pill')) if (seen(el) && el.scrollWidth > el.clientWidth + 1) out.push(`${view}: text cut in "${el.textContent.trim().slice(0, 20)}"`);
    for (const el of body.querySelectorAll('.btn, .panel-row.pick')) if (seen(el) && el.getBoundingClientRect().height < 24) out.push(`${view}: "${el.textContent.trim().slice(0, 20)}" is under 24px tall`);
    // siblings in a panel head or a row never sit on top of each other
    for (const row of body.querySelectorAll('.panel-head, .panel-trail, .panel-row')) {
      const kids = [...row.children].filter(seen).map((k) => k.getBoundingClientRect());
      for (let i = 0; i < kids.length; i++) for (let j = i + 1; j < kids.length; j++) {
        const x = Math.min(kids[i].right, kids[j].right) - Math.max(kids[i].left, kids[j].left), y = Math.min(kids[i].bottom, kids[j].bottom) - Math.max(kids[i].top, kids[j].top);
        if (x > 1 && y > 1) out.push(`${view}: two things overlap in "${row.textContent.trim().slice(0, 24)}"`);
      }
    }
    if (document.documentElement.scrollWidth > innerWidth + 1) out.push(`${view}: the page scrolls sideways`);
    const prim = [...body.querySelectorAll('.btn.primary')].filter(seen);
    if (prim.length > 1) out.push(`${view}: more than one primary action in view`);
    return out;
  }, view);
  try {
    for (const [w, h] of WIDTHS) for (const sc of [1, 1.4]) {
      await tools.setViewportSize({ width: w, height: h });
      await tools.goto('about:blank'); await tools.goto(APP); await tools.waitForSelector('button.newtab');
      await tools.evaluate(async (sc) => { const { state } = await import(new URL('js/state.js', location.href).href), { applyAppearance } = await import(new URL('js/appearance.js', location.href).href); state.settings.textScale = sc; applyAppearance(state.settings); }, sc);
      const tag = `${w} tools text${sc}`;
      const add = (fs) => { combos++; for (const f of fs) { if (!results.has(f)) results.set(f, { example: f, combos: [] }); results.get(f).combos.push(tag); } };
      await tools.evaluate(() => document.querySelector('#railMocks').click());
      const shop = tools.locator('#sectionView .panel-row.pick', { hasText: 'a shop API' });
      await shop.waitFor(); await shop.click(); await tools.waitForTimeout(250);
      add(await spill('mocks stopped'));
      await tools.locator('#sectionView .panel-trail .btn', { hasText: /^Start$/ }).click();
      await tools.waitForSelector('#sectionView .panel code.inline');
      const url = await tools.locator('#sectionView .panel code.inline').first().textContent();
      for (const [m, path] of [['GET', '/orders'], ['DELETE', '/orders/9'], ['GET', '/a/long/path/that/no/saved/example/answers/at/all?with=a&query=too']]) await fetch(url + path, { method: m }).catch(() => {});
      await tools.waitForFunction(() => document.querySelectorAll('#sectionView table.grid tbody tr').length >= 3, null, { timeout: 8000 });
      add(await spill('mocks running'));
      await tools.locator('#sectionView .panel-trail .btn', { hasText: 'Stop' }).click();
      await tools.locator('#sectionView .panel-trail .btn', { hasText: /^Start$/ }).waitFor();
      await tools.locator('#sectionView .panel-row.pick', { hasText: 'billing' }).click(); await tools.waitForTimeout(250);
      add(await spill('mocks nothing to answer'));
      await tools.evaluate(() => document.querySelector('#railDocs').click());
      await tools.waitForFunction(() => /Docs/.test(document.querySelector('#sectionView h1, #sectionView .page-head')?.textContent || ''));
      await tools.waitForTimeout(250);
      add(await spill('docs'));
      if (await tools.evaluate(() => !document.querySelector('#railMonitors').hidden)) { // the steps to a first monitor (a folder with no monitor yet)
        await tools.evaluate(() => document.querySelector('#railMonitors').click());
        await tools.waitForSelector('#sectionView .page-head'); await tools.waitForTimeout(300);
        add(await spill('monitors'));
      }
    }
  } finally {
    await tools.evaluate(async (ids) => { const { backend } = await import(new URL('js/state.js', location.href).href); const { api } = await import(new URL('js/storage.js', location.href).href);
      for (const id of ids) { await api('POST', '/api/mocks/stop', { id }).catch(() => {}); await backend.collections.remove(id).catch(() => {}); } }, ids).catch(() => {});
    await tools.close();
  }
}

await browser.close();
console.log(`${combos} combinations checked`);
if (pageErrors.length) console.log('PAGE ERRORS:\n  ' + [...new Set(pageErrors)].join('\n  '));
if (!results.size && !pageErrors.length) { console.log('PASS: no layout failures'); process.exit(0); }
for (const [, { example, combos: c }] of [...results].sort((a, b) => b[1].combos.length - a[1].combos.length)) {
  console.log(`FAIL x${c.length}: ${example}\n    e.g. ${c.slice(0, 4).join(' | ')}`);
}
process.exit(1);
