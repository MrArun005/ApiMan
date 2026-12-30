// Consistency check: the same component has the same numbers on every screen.
//   python3 server.py --port 5599 --no-browser --data "$(mktemp -d)" &
//   APP=http://127.0.0.1:5599/ node tools/consistency-check.mjs      (must end with: PASS: every component has one set of values)
// It opens the app's screens (the workspace, every section of the rail, Settings' tabs, the palette, the AI dialog), measures
// each component's box and type (height, padding, radius, font size, weight, line height) and fails when one component is
// found with two different sets. A variant the design system declares (DESIGN.md) is its own entry below, never an exception
// added to make a failure go away. Colour is left out on purpose: it changes with state and tone, and ui-lint owns it.
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const { chromium } = (() => { if (process.env.PLAYWRIGHT) return require(process.env.PLAYWRIGHT); try { return require('playwright'); } catch { return createRequire('/')('playwright'); } })();
const APP = process.env.APP || 'http://127.0.0.1:5599/';
try { await fetch(APP, { signal: AbortSignal.timeout(5000) }); } catch { console.error(`ApiMan isn't running at ${APP}`); process.exit(2); }

const MEASURE = () => {
  const not = ':not(.icon):not(.primary):not(.ghost):not(.danger)';
  const C = { // component -> the selector that finds it. Declared variants are separate components.
    'Button': `.btn:not(.small)${not}`, 'Button small': `.btn.small${not}`,
    'Button primary': '.btn.primary:not(.small):not(.welcome .btn)', 'Button primary small': '.btn.primary.small',
    'Welcome paste box (the one large field of the app)': '.welcome input', 'Welcome paste button': '.welcome .btn.primary',
    'Button ghost': '.btn.ghost:not(.small):not(.icon)', 'Button ghost small': '.btn.ghost.small:not(.icon):not(#respTools.icons .btn)',
    'Button icon': '.btn.icon:not(.small):not(.newtab)', 'Button icon small': '.btn.icon.small, #respTools.icons .tool-group .btn',
    'Tab strip button': '.btn.icon.newtab',
    'Input': 'input:not([type=checkbox]):not([type=range]):not([type=file]):not([type=color]):not(.bare):not(.title):not(.small):not(.code):not(table input):not(.search-field input):not(#url):not(.welcome input)',
    'Input code (paths, addresses, tokens: the code font at the code size)': 'input.code:not(.bare):not(.small):not(table input):not(.welcome input)',
    'Select': 'select:not(.small):not(.bare):not(table select):not(.reqbar select)', 'Select small': 'select.small:not(table select)',
    'Checkbox': 'input[type=checkbox]', 'Field label': '.field > .label, .field > label', 'Hint': '.hint',
    'Segmented option': '.seg:not(.block) > .seg-btn', 'Segmented option (block: the options share the width)': '.seg.block > .seg-btn',
    'Tab': '.tab', 'Badge': '.pill', 'State': '.state', 'Kbd': 'kbd', 'Method tag': '.mtag', 'Inline code': 'code.inline',
    'Panel (padded)': '.panel:not(.flush)', 'Panel (flush)': '.panel.flush', 'Panel title': '.panel-head strong', 'Panel head line': '.panel-head > span',
    'Panel row': '.panel-row', 'Panel row title': '.panel-row-text strong', 'Panel foot': '.panel-foot',
    'Stat value': '.stat-value', 'Stat label': '.stat-label',
    'Table head cell': 'table.grid th', 'Table cell': 'table.grid td', 'KV table head cell': 'table.kv th',
    'Page title': '.page-title', 'Page sub': '.page-sub', 'Section head': '.section-head strong',
    'Dialog title': '.dlg-head h2', 'Dialog head': 'dialog[open] .dlg-head', 'Dialog foot': 'dialog[open] .dlg-foot',
    'List row': '.row', 'Empty state title': '.empty-state.fill > strong', 'Empty state text': '.empty-state.fill > p',
    'Menu item': '.popover .mi:not(:has(.mi-tab))', 'Step mark': '.tl-mark', 'Step title': '.tl-text',
  };
  const BOX = ['height', 'paddingLeft', 'paddingRight', 'borderRadius'], TEXT = ['fontSize', 'fontWeight', 'lineHeight', 'letterSpacing', 'textTransform'];
  const NO_HEIGHT = /^(Panel|Table cell|List row|Step title|Hint|Dialog (head|foot)|Panel row$|Panel head line|Empty state text|Page sub|Menu item)/; // as tall as what it holds
  const NO_SIDE = /^(Table (head )?cell|KV table head cell|List row|Tab$|Button icon|Tab strip button|Checkbox|Step mark|Input$|Input code|Select)/; // an edge that lines up with its container, an indent, or a square
  const out = [];
  for (const [name, sel] of Object.entries(C)) for (const el of document.querySelectorAll(sel)) {
    if (!el.getClientRects().length || el.closest('[hidden], .CodeMirror')) continue;
    const c = getComputedStyle(el); if (c.visibility === 'hidden') continue;
    const v = {};
    for (const k of BOX) { if (k === 'height' ? NO_HEIGHT.test(name) : (k !== 'borderRadius' && NO_SIDE.test(name))) continue; v[k] = k === 'height' ? `${Math.round(el.getBoundingClientRect().height)}px` : c[k]; }
    for (const k of TEXT) { if (k === 'fontWeight' && /^(Table cell|List row|Step title)/.test(name)) continue; v[k] = c[k]; } // the first column, the chosen row and the current step carry more weight
    out.push({ comp: name, v, text: (el.textContent || el.value || el.getAttribute('aria-label') || '').trim().slice(0, 24) });
  }
  return out;
};

const browser = await chromium.launch(process.env.CHROMIUM ? { executablePath: process.env.CHROMIUM } : {});
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
const errors = []; page.on('pageerror', (e) => errors.push(e.message));
await page.goto(APP); await page.waitForSelector('button.newtab');
const ids = await page.evaluate(async () => { // two collections made for the check, removed at the end
  const { backend } = await import(new URL('js/state.js', location.href).href);
  const ex = [{ name: '200 OK', code: 200, status: 'OK', header: [{ key: 'Content-Type', value: 'application/json' }], body: '{"ok":true}' }];
  const req = (method, name, path, response = []) => ({ name, request: { method, header: [{ key: 'Accept', value: 'application/json' }], url: { raw: `{{baseUrl}}${path}?page=1`, query: [{ key: 'page', value: '1' }] } }, response });
  const schema = 'https://schema.getpostman.com/json/collection/v2.1.0/collection.json';
  return [await backend.collections.create({ info: { name: 'Consistency check: shop', schema }, item: [req('GET', 'List orders', '/orders', ex), req('POST', 'Place order', '/orders', ex), req('DELETE', 'Cancel order', '/orders/9')] }),
    await backend.collections.create({ info: { name: 'Consistency check: billing', schema }, item: [req('POST', 'Create invoice', '/invoices')] })];
});
const records = [];
const take = async (screen) => { await page.mouse.move(2, 898); await page.waitForTimeout(250); for (const r of await page.evaluate(MEASURE)) records.push({ screen, ...r }); };
const esc = async () => { for (let i = 0; i < 3; i++) { await page.keyboard.press('Escape'); await page.waitForTimeout(120); } };
try {
  await page.reload(); await page.waitForSelector('button.newtab'); await page.waitForTimeout(600);
  await take('welcome');
  const row = page.locator('.side .row', { hasText: 'Consistency check: shop' }).first();
  if (await row.count()) { await row.click(); await page.waitForTimeout(300); await page.locator('.side .row', { hasText: 'List orders' }).first().click().catch(() => {}); await page.waitForTimeout(400); }
  await take('request');
  for (const tab of ['#tab-headers', '#tab-body', '#tab-auth', '#tab-scripts']) { await page.locator(tab).click().catch(() => {}); await page.waitForTimeout(250); await take(`request ${tab}`); }
  for (const name of ['Envs', 'History']) { await page.locator('.side [role=tab]', { hasText: name }).click().catch(() => {}); await page.waitForTimeout(250); await take(`sidebar ${name}`); }
  await page.locator('.side [role=tab]', { hasText: 'Collections' }).click().catch(() => {});
  for (const id of ['railAutomation', 'railMonitors', 'railChanges', 'railMocks', 'railDocs']) {
    if (await page.evaluate((i) => document.getElementById(i).hidden, id)) continue;
    await page.evaluate((i) => document.getElementById(i).click(), id); await page.waitForTimeout(1200); await take(id);
  }
  await page.evaluate(() => document.getElementById('railRequests').click()); await page.waitForTimeout(300);
  await page.click('#btnSettings'); await page.waitForTimeout(500); await take('settings');
  for (const name of ['Requests', 'Network', 'Data']) { await page.locator('#dlgBody [role=tab]', { hasText: name }).click().catch(() => {}); await page.waitForTimeout(250); await take(`settings ${name}`); }
  await esc();
  await page.keyboard.press('Control+k'); await page.waitForTimeout(400); await take('palette'); await esc();
  await page.click('#btnNew').catch(() => {}); await page.waitForTimeout(300); await take('new menu'); await esc();
  await page.click('#btnCode').catch(() => {}); await page.waitForTimeout(500); await take('code dialog'); await esc();
  for (const tab of ['apps', 'models']) { await page.evaluate((t) => import(new URL('js/ai-ui.js', location.href).href).then((m) => m.openAi(t)), tab).catch(() => {}); await page.waitForTimeout(1200); await take(`ai ${tab}`); await esc(); }
} finally {
  await page.evaluate(async (ids) => { const { backend } = await import(new URL('js/state.js', location.href).href); for (const id of ids) await backend.collections.remove(id).catch(() => {}); }, ids).catch(() => {});
  await browser.close();
}

const by = new Map();
for (const r of records) {
  const key = JSON.stringify(r.v);
  if (!by.has(r.comp)) by.set(r.comp, new Map());
  const m = by.get(r.comp); if (!m.has(key)) m.set(key, { n: 0, screens: new Set(), eg: r.text });
  const d = m.get(key); d.n += 1; d.screens.add(r.screen);
}
let fails = 0;
for (const [comp, variants] of [...by].sort()) {
  if (variants.size < 2) continue;
  fails += 1;
  const vs = [...variants].map(([k, d]) => [JSON.parse(k), d]).sort((a, b) => b[1].n - a[1].n);
  const diff = Object.keys(vs[0][0]).filter((p) => new Set(vs.map(([v]) => v[p])).size > 1);
  console.log(`FAIL ${comp}: ${variants.size} sets of values (differs in ${diff.join(', ')})`);
  for (const [v, d] of vs) console.log(`    x${d.n}  ${diff.map((p) => `${p} ${v[p]}`).join(', ')}   on ${[...d.screens].slice(0, 5).join(', ')}   e.g. "${d.eg}"`);
}
console.log(`${records.length} elements of ${by.size} components measured`);
if (errors.length) console.log('PAGE ERRORS:\n  ' + [...new Set(errors)].join('\n  '));
if (!fails && !errors.length) { console.log('PASS: every component has one set of values'); process.exit(0); }
process.exit(1);
