// YAML: the block subset OpenAPI specs use.
// Pure: no DOM, and it imports only pure modules (tests/js loads it in Node).
// ---------- YAML (the block subset OpenAPI specs use) ----------
/** JSON, or the YAML that API specs use: mappings, sequences, quoted/plain/flow scalars, | and > blocks, << merges. */
export function parseSpecText(text) {
  const t = String(text).replace(/^﻿/, '');
  if (/^\s*[[{]/.test(t)) { try { return JSON.parse(t); } catch (_) { /* flow-style YAML */ } }
  return parseYaml(t);
}
function parseYaml(src) {
  const lines = String(src).replace(/\r\n?/g, '\n').split('\n');
  let i = 0;
  const fail = (msg) => { throw new Error(`YAML line ${i + 1}: ${msg}`); };
  const indentOf = (l) => l.match(/^ */)[0].length;
  const blank = (l) => /^\s*$/.test(l);
  const ignorable = (l) => /^\s*(#.*)?$/.test(l) || /^(---|\.\.\.)(\s.*)?$/.test(l) || /^%/.test(l);
  const skip = () => { while (i < lines.length && ignorable(lines[i])) i++; };
  const isItem = (t) => /^-(\s|$)/.test(t);
  // End index of the quoted string starting at t[0], or -1 when it isn't closed.
  const quoteEnd = (t) => {
    const q = t[0];
    for (let j = 1; j < t.length; j++) {
      if (q === '"' && t[j] === '\\') j++;
      else if (t[j] === q) { if (q === "'" && t[j + 1] === q) j++; else return j; }
    }
    return -1;
  };
  const stripComment = (s) => {
    let q = null;
    for (let k = 0; k < s.length; k++) {
      const c = s[k];
      if (q) {
        if (q === '"' && c === '\\') k++;
        else if (c === q) { if (q === "'" && s[k + 1] === "'") k++; else q = null; }
      } else if ((c === '"' || c === "'") && (k === 0 || /[\s[{,:-]/.test(s[k - 1]))) q = c;
      else if (c === '#' && (k === 0 || /\s/.test(s[k - 1]))) return s.slice(0, k).trimEnd();
    }
    return s.trimEnd();
  };
  const unquote = (s) => {
    if (s[0] === "'") return s.slice(1, -1).replace(/''/g, "'");
    return s.slice(1, -1).replace(/\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|[\s\S])/g, (m, e) => {
      if (/^[xuU]./.test(e)) return String.fromCodePoint(parseInt(e.slice(1), 16));
      return { n: '\n', t: '\t', r: '\r', 0: '\0', b: '\b', f: '\f', e: '\x1b', _: ' ', N: '\u0085' }[e] ?? e;
    });
  };
  const plain = (s) => {
    s = s.trim();
    if (s === '' || s === '~' || /^null$/i.test(s)) return null;
    if (/^(true|false)$/i.test(s)) return s.toLowerCase() === 'true';
    if (/^[-+]?\d+$/.test(s)) { const n = Number(s); return Number.isSafeInteger(n) ? n : s; }
    if (/^0x[0-9a-fA-F]+$/.test(s)) return parseInt(s, 16);
    if (/^[-+]?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?$/.test(s)) return Number(s);
    if (/^[-+]?\.inf$/i.test(s)) return s[0] === '-' ? -Infinity : Infinity;
    if (/^\.nan$/i.test(s)) return NaN;
    return s;
  };
  // Flow collections: [a, b], {k: v}, nested, with quoted or plain scalars.
  const flow = (s) => {
    let p = 0;
    const ws = () => { while (p < s.length && /\s/.test(s[p])) p++; };
    const scalar = (stops) => {
      ws();
      if (s[p] === '"' || s[p] === "'") {
        const e = quoteEnd(s.slice(p));
        if (e < 0) fail('unclosed quote');
        const out = unquote(s.slice(p, p + e + 1)); p += e + 1; return out;
      }
      let j = p;
      while (j < s.length && !stops.includes(s[j]) && !(s[j] === ':' && /[\s,\]}]/.test(s[j + 1] ?? ' '))) j++;
      const out = plain(s.slice(p, j)); p = j; return out;
    };
    const value = () => {
      ws();
      if (s[p] === '[') {
        p++; const arr = [];
        for (;;) {
          ws(); if (s[p] === ']') { p++; return arr; } if (p >= s.length) fail('unclosed [');
          arr.push(value()); ws(); if (s[p] === ',') p++; else if (s[p] !== ']') fail('expected , or ]');
        }
      }
      if (s[p] === '{') {
        p++; const obj = {};
        for (;;) {
          ws(); if (s[p] === '}') { p++; return obj; } if (p >= s.length) fail('unclosed {');
          const k = scalar(',}'); ws();
          let v = null;
          if (s[p] === ':') { p++; v = value(); }
          Object.defineProperty(obj, String(k), { value: v, enumerable: true, writable: true, configurable: true });
          ws(); if (s[p] === ',') p++; else if (s[p] !== '}') fail('expected , or }');
        }
      }
      return scalar(',]}');
    };
    const v = value(); ws();
    if (p < s.length) fail(`unexpected "${s.slice(p, p + 10)}"`);
    return v;
  };
  const balanced = (s) => {
    let d = 0, q = null;
    for (let k = 0; k < s.length; k++) {
      const c = s[k];
      if (q) { if (q === '"' && c === '\\') k++; else if (c === q) q = null; } else if (c === '"' || c === "'") q = c; else if ('[{'.includes(c)) d++; else if (']}'.includes(c)) d--;
    }
    return d <= 0 && !q;
  };
  const splitKey = (t) => {
    if (t[0] === '"' || t[0] === "'") {
      const e = quoteEnd(t);
      if (e < 0) return null;
      const m = t.slice(e + 1).match(/^\s*:(\s+|$)/);
      return m ? { key: unquote(t.slice(0, e + 1)), rest: t.slice(e + 1 + m[0].length) } : null;
    }
    if (/^[[{]/.test(t) || isItem(t)) return null;
    const m = t.match(/^(.*?):(\s+|$)/);
    return m ? { key: m[1].trim(), rest: t.slice(m[0].length) } : null;
  };
  const blockScalar = (header, ind) => {
    const m = header.match(/^([|>])([+-]?)(\d?)([+-]?)$/);
    const style = m[1], chomp = m[2] || m[4], explicit = Number(m[3]) || 0;
    const raw = [];
    while (i < lines.length && (blank(lines[i]) || indentOf(lines[i]) > ind)) raw.push(lines[i++]);
    let bi = explicit ? ind + explicit : 0;
    if (!bi) { const first = raw.find((l) => !blank(l)); bi = first ? indentOf(first) : ind + 1; }
    const body = raw.map((l) => l.slice(bi));
    let trailing = 0;
    while (body.length && body[body.length - 1].trim() === '') { body.pop(); trailing++; }
    let out = '';
    if (style === '|') out = body.join('\n');
    else {
      body.forEach((l, k) => {
        if (k === 0) { out = l; return; }
        const prev = body[k - 1];
        if (l === '') out += '\n';
        else if (prev === '' || /^\s/.test(l) || /^\s/.test(prev)) out += (prev === '' ? '' : '\n') + l;
        else out += ' ' + l;
      });
    }
    if (!body.length) return '';
    if (chomp === '-') return out;
    if (chomp === '+') return out + '\n'.repeat(trailing + 1);
    return out + '\n';
  };
  // A scalar that began on the line just consumed, continuing over deeper-indented lines.
  const inlineValue = (rest, ind) => {
    rest = rest.replace(/^(&\S+|!\S*)\s*/, '').replace(/^(&\S+|!\S*)\s*/, '');
    if (/^\*\S+$/.test(rest)) fail('YAML aliases (*name) aren\'t supported; save the spec as JSON instead.');
    if (/^[|>][+-]?\d?[+-]?$/.test(rest)) return blockScalar(rest, ind);
    if (rest === '') return undefined;
    let text = rest;
    const quoted = /^["']/.test(text), flowy = /^[[{]/.test(text);
    const open = () => (quoted && quoteEnd(text) < 0) || (flowy && !balanced(text));
    while (i < lines.length && (blank(lines[i]) || indentOf(lines[i]) > ind)) {
      if ((quoted || flowy) && !open()) break;
      const nxt = lines[i].trim();
      if (quoted) { text += '\n' + nxt; i++; continue; } // folded below
      if (!open() && /^#/.test(nxt)) break;
      if (nxt === '') {
        let j = i; while (j < lines.length && blank(lines[j])) j++;
        if (j >= lines.length || indentOf(lines[j]) <= ind) break; // trailing blanks end the scalar
        text += '\n'; i = j; continue;
      }
      text += (text.endsWith('\n') ? '' : ' ') + (open() ? nxt : stripComment(nxt));
      i++;
    }
    if (open()) fail('unclosed quote or bracket');
    if (quoted) {
      const e = quoteEnd(text);
      if (text.slice(e + 1).trim()) fail(`unexpected text after a quoted value: "${text.slice(e + 1, e + 21).trim()}"`);
      // line folding: one line break becomes a space, each blank line a newline
      return unquote(text.slice(0, e + 1).replace(/[ \t]*\n((?:[ \t]*\n)*)[ \t]*/g, (m, blanks) => (blanks ? '\n'.repeat(blanks.split('\n').length - 1) : ' ')));
    }
    if (flowy) return flow(text);
    return plain(text.replace(/ ?\n ?/g, '\n'));
  };
  const node = (minIndent) => {
    skip();
    if (i >= lines.length) return null;
    const ind = indentOf(lines[i]);
    if (ind < minIndent) return null;
    const t = stripComment(lines[i].slice(ind));
    if (isItem(t)) return seq(ind);
    if (splitKey(t)) return map(ind);
    i++;
    return inlineValue(t, ind - 1) ?? null;
  };
  const afterKey = (rest, ind) => {
    const v = inlineValue(rest, ind);
    if (v !== undefined) return v;
    skip();
    if (i >= lines.length) return null;
    const ni = indentOf(lines[i]);
    if (ni > ind) return node(ind + 1);
    if (ni === ind && isItem(lines[i].slice(ind))) return seq(ind);
    return null;
  };
  const map = (ind) => {
    const obj = {};
    for (;;) {
      skip();
      if (i >= lines.length) break;
      const li = indentOf(lines[i]);
      if (li < ind) break;
      if (li > ind) fail('unexpected indentation');
      const t = stripComment(lines[i].slice(ind));
      if (isItem(t)) break;
      const kv = splitKey(t);
      if (!kv) fail(`expected "key: value", got "${t.slice(0, 40)}"`);
      i++;
      const v = afterKey(kv.rest, ind);
      if (kv.key === '<<' && v && typeof v === 'object') Object.assign(obj, ...(Array.isArray(v) ? v : [v]));
      else Object.defineProperty(obj, kv.key, { value: v, enumerable: true, writable: true, configurable: true }); // "__proto__" stays a plain key
    }
    return obj;
  };
  const seq = (ind) => {
    const arr = [];
    for (;;) {
      skip();
      if (i >= lines.length || indentOf(lines[i]) !== ind) break;
      const t = stripComment(lines[i].slice(ind));
      if (!isItem(t)) break;
      const after = t.slice(1);
      const pad = after.match(/^\s*/)[0].length;
      const item = after.slice(pad);
      if (item === '') { i++; skip(); arr.push(i < lines.length && indentOf(lines[i]) > ind ? node(ind + 1) : null); continue; }
      if (isItem(item) || splitKey(item)) { lines[i] = ' '.repeat(ind + 1 + pad) + item; arr.push(node(ind + 1)); continue; } // "- key: v" opens a mapping at the item's column
      i++;
      arr.push(inlineValue(item, ind) ?? null);
    }
    return arr;
  };
  const out = node(0);
  skip();
  if (i < lines.length) fail('unexpected content (check the indentation)');
  return out;
}
