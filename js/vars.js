// Variables: {{name}} resolution, dynamic variables, cycles and missing names.
// Pure: no DOM, and it imports only pure modules (tests/js loads it in Node).
import { uid } from './util.js';

// =====================================================================================================
// Variables
// =====================================================================================================
export const envObj = (doc) => Object.fromEntries((doc && doc.values || []).filter((v) => v && v.key && v.enabled !== false).map((v) => [v.key, String(v.value ?? '')]));
export const colObj = (col) => Object.fromEntries((col && col.variable || []).filter((v) => v && v.key && !v.disabled).map((v) => [v.key, String(v.value ?? '')]));
// Postman's precedence: local > iteration data (Runner data file) > environment > collection > globals
export const merged = (sc) => ({ ...sc.globals, ...sc.collection, ...sc.environment, ...(sc.data || {}), ...sc.local });

const FIRST = ['Ada', 'Lin', 'Sam', 'Ravi', 'Mia', 'Noah', 'Zoe', 'Omar'];
let dynMemo = null; // while a view needs stable values (Generate code): each {{$dynamic}} keeps the value it got first
/** On: every {{$dynamic}} keeps the first value it gets until switched off (a fresh set each time it is switched on). */
export function holdDynamicValues(on) { dynMemo = on ? new Map() : null; }
export function dynamicVar(name) {
  if (dynMemo && dynMemo.has(name)) return dynMemo.get(name);
  const v = dynamicVarNow(name);
  if (dynMemo && v !== undefined) dynMemo.set(name, v);
  return v;
}
export function dynamicVarNow(name) {
  const rnd = (n) => Math.floor(Math.random() * n);
  switch (name) {
    case '$guid': case '$randomUUID': return uid();
    case '$timestamp': return String(Math.floor(Date.now() / 1000));
    case '$isoTimestamp': return new Date().toISOString();
    case '$randomInt': return String(rnd(1001));
    case '$randomFirstName': return FIRST[rnd(FIRST.length)];
    case '$randomEmail': return `user${rnd(1e6)}@example.com`;
    case '$randomBoolean': return String(Math.random() < 0.5);
    default: return undefined;
  }
}
export const VAR_RE = /{{\s*([^{}]+?)\s*}}/g;
export function resolve(str, vars) {
  let s = String(str ?? '');
  for (let pass = 0; pass < 10 && s.includes('{{'); pass++) {
    const next = s.replace(VAR_RE, (m, k) => (Object.hasOwn(vars, k) ? vars[k] : (dynamicVar(k) ?? m)));
    if (next === s) break;
    s = next;
  }
  return s;
}
/** The loop a variable is part of ({{a}} → {{b}} → {{a}}), as names, or null. */
export function varCycle(name, vars, path = []) {
  if (path.includes(name)) return [...path.slice(path.indexOf(name)), name];
  if (!Object.hasOwn(vars, name)) return null;
  for (const m of String(vars[name]).matchAll(VAR_RE)) { const c = varCycle(m[1], vars, [...path, name]); if (c) return c; }
  return null;
}
/** Why {{names}} didn't resolve: one that refers to itself says so; the others aren't defined. */
export function missingVarMessage(missing, vars) {
  const loop = missing.map((k) => varCycle(k, vars)).find(Boolean);
  if (loop) return `Variable {{${loop[0]}}} refers to itself (${loop.join(' → ')}). Change one of them to a value.`;
  const deep = missing.filter((k) => Object.hasOwn(vars, k));
  if (deep.length) return `Variable {{${deep[0]}}} nests other variables more than 10 levels deep.`;
  return `Unknown variable${missing.length > 1 ? 's' : ''} ${missing.map((v) => `{{${v}}}`).join(', ')}. Define ${missing.length > 1 ? 'them' : 'it'} in the environment, the collection, or Globals.`;
}
/** The preview of a value: nested variables resolved like a send, {{$dynamic}} ones shown as ‹$name›. */
export function resolvePreview(str, vars) {
  let s = String(str ?? '');
  for (let pass = 0; pass < 10 && s.includes('{{'); pass++) {
    const next = s.replace(VAR_RE, (m, k) => (Object.hasOwn(vars, k) ? vars[k] : k.startsWith('$') && dynamicVarNow(k) !== undefined ? `‹${k}›` : m));
    if (next === s) break;
    s = next;
  }
  return s;
}
export function unresolved(strings) {
  const out = new Set();
  for (const s of strings) for (const m of String(s ?? '').matchAll(VAR_RE)) out.add(m[1]);
  return [...out];
}
