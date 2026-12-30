// ApiMan monkey check: a seeded random walk through the real app. It clicks, types and presses keys anywhere a person
// could, thousands of times, and fails on what is always a bug: an uncaught error on the page, a console error, a 5xx
// from ApiMan's own server, the page going blank, or a control spilling out of the window.
//
//   APP=http://127.0.0.1:5577/ node tools/monkey-check.mjs            # 400 steps, one seed
//   STEPS=5000 SEEDS=1,2,3 APP=... node tools/monkey-check.mjs        # what the nightly workflow runs
//   SEED=17 STEPS=900 APP=... node tools/monkey-check.mjs             # replay a failure (it prints its seed)
//
// Point it at a throwaway data folder: it creates, edits and deletes things there. It starts from Try the demo, so
// there's something to work on. It never leaves this computer: actions that sign in, update ApiMan, switch the data
// folder or open other sites are skipped, and requests to anywhere but 127.0.0.1 are answered here, not sent.
import { createRequire } from 'module';
import { mkdirSync } from 'fs';
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT || 'playwright');
const APP = process.env.APP || 'http://127.0.0.1:5577/';
const STEPS = Number(process.env.STEPS) || 400;
const SEEDS = (process.env.SEED || process.env.SEEDS || String(Date.now() % 100000)).split(',').map(Number);
const OUT = process.env.OUT || 'monkey-failures';

// Never: leave the machine, change ApiMan itself, or pick another data folder.
const SKIP = /sign ?in|sign out|github|gitlab|update|restart|install|download|change…|change\.\.\.|data folder|open a folder|use a folder|link a folder|import a zip|connect|token|publish|push|pull|sync|propose|fetch|clone|delete repo|quit/i;
const TEXTS = ['', 'a', 'hello world', '{{baseUrl}}/products', '{{nope}}', '{"a": 1}', '[1, 2', '<x>', '😀 漢字', "it's \"quoted\"", ' '.repeat(5), 'x'.repeat(300), '/', '?q=1&b', '0', '-1', 'null', '\\'];
const KEYS = ['Escape', 'Enter', 'Tab', 'Shift+Tab', 'ArrowDown', 'ArrowUp', 'Control+k', 'Control+Enter', 'Control+s', 'Control+b', '/', 'Backspace', 'Delete', 'Home', 'End', 'Shift+F10'];

function rng(seed) {
  let a = Math.imul(seed ^ 0x9E3779B9, 2654435761) >>> 0; // spread nearby seeds apart
  const r = () => { a = (a + 0x6D2B79F5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  return { r, pick: (xs) => xs[Math.floor(r() * xs.length)] };
}

try { await fetch(APP, { signal: AbortSignal.timeout(5000) }); } catch {
  console.error(`ApiMan isn't running at ${APP}: start it with python3 server.py --port 5577 --no-browser --data "$(mktemp -d)" (or set APP)`);
  process.exit(2);
}

const browser = await chromium.launch(process.env.CHROMIUM ? { executablePath: process.env.CHROMIUM } : {});
let failed = 0;
for (const seed of SEEDS) failed += await walk(seed) ? 0 : 1;
await browser.close();
console.log(failed ? `FAIL: ${failed} of ${SEEDS.length} walks found a problem` : `PASS: ${SEEDS.length} walk(s) of ${STEPS} steps, no problems`);
process.exit(failed ? 1 : 0);

async function walk(seed) {
  const g = rng(seed);
  const widths = [[1440, 900], [1024, 768], [768, 800], [390, 844]];
  const [w, h] = g.pick(widths);
  const ctx = await browser.newContext({ viewport: { width: w, height: h } });
  const page = await ctx.newPage();
  const problems = [];
  const log = [];
  const appOrigin = new URL(APP).origin;
  page.on('pageerror', (e) => problems.push(`uncaught error: ${e.message}`));
  page.on('console', (m) => { if (m.type() === 'error' && !/Failed to load resource/.test(m.text())) problems.push(`console error: ${m.text()}`); });
  page.on('response', (r) => { if (r.url().startsWith(appOrigin) && r.status() >= 500) problems.push(`server ${r.status()} on ${r.request().method()} ${new URL(r.url()).pathname}`); });
  page.on('dialog', (d) => d.dismiss().catch(() => {}));
  page.on('popup', (p) => p.close().catch(() => {}));
  page.on('filechooser', () => {}); // a file picker opened: nothing is chosen
  // The page itself only talks to ApiMan; anything else it tries (a link, an image) is answered here.
  await ctx.route((url) => !url.href.startsWith(appOrigin), (route) => route.fulfill({ status: 204, body: '' }));
  // Sends go through ApiMan's /api/send: only the demo shop and other local addresses are really sent.
  await ctx.route(`${appOrigin}/api/send`, async (route) => {
    let target = '';
    try { target = new URL(JSON.parse(route.request().postData() || '{}').url).hostname; } catch { /* not a URL */ }
    if (['127.0.0.1', 'localhost'].includes(target)) return route.continue();
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ status: 200, reason: 'OK', headers: [['Content-Type', 'application/json']], body: '{"monkey": true}', bodyBase64: null, binary: false, size: 16, truncated: false, timeMs: 1, finalUrl: target ? `https://${target}/` : '', redirectStripped: [], redirects: 0 }) });
  });

  await page.goto(APP);
  await page.waitForTimeout(800);
  if (await page.$('[data-act="demo"]')) { await page.click('[data-act="demo"]'); await page.waitForTimeout(800); }

  let ok = true;
  for (let step = 0; step < STEPS && ok; step++) {
    const action = await act(page, g).catch((e) => `(action failed: ${e.message.split('\n')[0]})`);
    log.push(`${step}: ${action}`);
    if (process.env.VERBOSE) console.log(`  ${step}: ${action}`);
    await page.waitForTimeout(30);
    if (step % 25 === 24 || problems.length) {
      const health = await page.evaluate(() => {
        const out = [];
        if (!document.body || !document.body.innerText.trim()) out.push('the page went blank');
        const vw = document.documentElement.clientWidth;
        for (const el of document.querySelectorAll('button, input, select, textarea')) {
          if (!el.offsetParent || el.closest('[hidden], dialog:not([open]), .CodeMirror, #popover')) continue;
          const r = el.getBoundingClientRect();
          let clipped = false; // inside a row that scrolls or clips sideways (tab strips): reachable by scrolling it
          for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
            if (/auto|scroll|hidden|clip/.test(getComputedStyle(p).overflowX) && p.getBoundingClientRect().right <= vw + 2) { clipped = true; break; }
          }
          if (r.width && r.right > vw + 2 && !clipped) out.push(`a control spills out of the window: ${el.id || el.className || el.tagName} (right ${Math.round(r.right)} > ${vw})`);
        }
        return out.slice(0, 3);
      }).catch(() => ['the page stopped answering']);
      problems.push(...health);
    }
    if (problems.length) ok = false;
  }

  if (!ok) {
    mkdirSync(OUT, { recursive: true });
    const shot = `${OUT}/seed-${seed}.png`;
    await page.screenshot({ path: shot }).catch(() => {});
    console.log(`\nSeed ${seed} (${w}x${h}) found a problem after ${log.length} steps:`);
    for (const p of [...new Set(problems)].slice(0, 5)) console.log(`  ${p}`);
    console.log('  last steps:');
    for (const l of log.slice(-15)) console.log(`    ${l}`);
    console.log(`  screenshot: ${shot}\n  replay: SEED=${seed} STEPS=${log.length} node tools/monkey-check.mjs`);
  } else console.log(`seed ${seed} (${w}x${h}): ${STEPS} steps, no problems`);
  await ctx.close();
  return ok;
}

/** One random thing a person could do: click something, type into a field, or press a key. */
async function act(page, g) {
  const roll = g.r();
  if (roll < 0.12) { const k = g.pick(KEYS); await page.keyboard.press(k); return `press ${k}`; }
  const targets = await page.evaluate(() => {
    for (const old of document.querySelectorAll('[data-monkey]')) delete old.dataset.monkey; // last step's marks
    const sel = 'button, [role=button], [role=tab], [role=menuitem], [role=radio], a[href], input, select, textarea, .row, .mi, summary, .CodeMirror';
    const topDialog = [...document.querySelectorAll('dialog[open]')].pop();
    const scope = topDialog || document; // a modal dialog takes the clicks, as it does for a person
    return [...scope.querySelectorAll(sel)].map((el, i) => {
      const r = el.getBoundingClientRect();
      const visible = r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth && getComputedStyle(el).visibility !== 'hidden';
      if (!visible || el.disabled) return null;
      el.dataset.monkey = String(i);
      const label = (el.getAttribute('aria-label') || el.title || el.textContent || el.placeholder || el.name || el.id || el.tagName).trim().replace(/\s+/g, ' ').slice(0, 60);
      return { id: String(i), tag: el.tagName.toLowerCase(), type: el.type || '', label, cm: el.classList.contains('CodeMirror') };
    }).filter(Boolean);
  });
  const safe = targets.filter((t) => !SKIP.test(t.label) && t.type !== 'file');
  if (!safe.length) { await page.keyboard.press('Escape'); return 'press Escape (nothing to click)'; }
  const t = g.pick(safe);
  const loc = page.locator(`[data-monkey="${t.id}"]`);
  if (t.tag === 'select') {
    const values = await loc.evaluate((el) => [...el.options].filter((o) => !o.disabled).map((o) => o.value));
    const v = g.pick(values.filter((x) => !SKIP.test(x) && x !== '__new') .concat(values.length ? [] : ['']));
    if (values.length) await loc.selectOption(v, { timeout: 1500 });
    return `select ${JSON.stringify(v)} in "${t.label}"`;
  }
  if ((t.tag === 'input' && !['checkbox', 'radio', 'button', 'submit', 'range', 'color'].includes(t.type)) || t.tag === 'textarea' || t.cm) {
    const text = g.pick(TEXTS);
    await loc.click({ timeout: 1500 });
    if (g.r() < 0.5) await page.keyboard.press('Control+a');
    await page.keyboard.insertText(text);
    return `type ${JSON.stringify(text.slice(0, 40))} into "${t.label}"`;
  }
  await loc.click({ timeout: 1500, button: g.r() < 0.08 ? 'right' : 'left' });
  return `click ${t.tag} "${t.label}"`;
}
