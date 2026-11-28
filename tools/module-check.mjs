#!/usr/bin/env node
// Checks the app's ES modules (js/*.js) link and evaluate in every order. Run: node tools/module-check.mjs
//   1. every `import { a } from './x.js'` names a module in js/ that exports `a`
//   2. no module reads another module's binding while modules are still evaluating, across an import cycle:
//      each module is loaded as the entry point in a fresh Node process. Entering at module Y evaluates every
//      module in Y's cycle before Y itself, so a load-time read of Y's const/let from inside the cycle throws
//      "Cannot access 'x' before initialization" there; in the browser it would depend on the import order.
//   3. pure modules (marked "Pure:" in their header) import only pure modules, so they load in Node without a DOM.
// The browser globals modules read at load time (navigator, location, document.querySelector) are stubbed; nothing else is.
import { readdirSync, readFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';

const dir = new URL('../js/', import.meta.url);
const files = readdirSync(dir).filter((f) => f.endsWith('.js')).sort();
const fails = [];
const src = Object.fromEntries(files.map((f) => [f, readFileSync(new URL(f, dir), 'utf8')]));
const pure = new Set(files.filter((f) => /^\/\/ Pure:/m.test(src[f].split('\nimport')[0].split('\nexport')[0])));

const STUBS = "globalThis.navigator ??= { platform: '', userAgent: '' }; globalThis.location ??= { hash: '', hostname: '' }; globalThis.document ??= { querySelector: () => null };";
const exportsOf = {};
for (const f of files) {
  if (f === 'main.js') continue; // the entry point starts the app; its imports are checked by name below
  const url = new URL(f, dir).href;
  try {
    const out = execFileSync(process.execPath, ['--input-type=module', '-e',
      `${STUBS} const ns = await import(${JSON.stringify(url)}); console.log(JSON.stringify(Object.keys(ns)));`], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] });
    exportsOf[f] = new Set(JSON.parse(out.trim().split('\n').pop()));
  } catch (e) {
    const msg = String(e.stderr || e.message).split('\n').find((l) => /Error/.test(l)) || e.message;
    fails.push(`${f} as the entry point: ${msg.trim()}`);
  }
}

for (const f of files) {
  for (const m of src[f].matchAll(/^import\s*\{([^}]*)\}\s*from\s*'([^']+)';/gm)) {
    const target = m[2].replace(/^\.\//, '');
    if (!m[2].startsWith('./') || !files.includes(target)) { fails.push(`${f}: imports ${m[2]}, which is not a module in js/`); continue; }
    if (pure.has(f) && !pure.has(target)) fails.push(`${f} is pure but imports ${target}, which isn't`);
    const have = exportsOf[target];
    if (have) for (const n of m[1].split(',').map((s) => s.trim()).filter(Boolean)) if (!have.has(n)) fails.push(`${f}: imports ${n} from ${target}, which doesn't export it`);
  }
  for (const m of src[f].matchAll(/^import\b(?!\s*\{[^}]*\}\s*from\s*'[^']+';)[^\n]*/gm)) fails.push(`${f}: unexpected import form: ${m[0]} (use import { names } from './x.js')`);
}

if (fails.length) { console.log(fails.map((f) => `FAIL ${f}`).join('\n')); process.exit(1); }
console.log(`${files.length} modules (${pure.size} pure): imports resolve, no load-time reads across a cycle`);
