// cURL command -> editor model.
// Pure: no DOM, and it imports only pure modules (tests/js loads it in Node).
import { blankEd, parseQuery } from './model.js';

// ---------- cURL ----------
function shellSplit(s) {
  const out = [];
  let cur = '', inTok = false;
  // a line continuation (bash \ or Windows ^ before a newline) joins lines outside quotes and in double quotes;
  // in single quotes a backslash is literal, so a body ending a line with \ keeps it
  const continuation = (at) => (s[at + 1] === '\n' ? 2 : s[at + 1] === '\r' && s[at + 2] === '\n' ? 3 : 0);
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (c === "'") {
      inTok = true;
      const j = s.indexOf("'", i + 1);
      if (j === -1) throw new Error('Unclosed single quote in the cURL command.');
      cur += s.slice(i + 1, j);
      i = j;
    } else if (c === '"') {
      inTok = true;
      i++;
      for (; i < s.length && s[i] !== '"'; i++) {
        if (s[i] === '\\' && continuation(i)) { i += continuation(i) - 1; continue; }
        if (s[i] === '\\' && i + 1 < s.length && '"\\$`'.includes(s[i + 1])) i++;
        cur += s[i];
      }
      if (i >= s.length) throw new Error('Unclosed double quote in the cURL command.');
    } else if (c === '$' && s[i + 1] === "'") {
      inTok = true;
      i += 2;
      for (; i < s.length && s[i] !== "'"; i++) {
        if (s[i] === '\\' && i + 1 < s.length) { i++; cur += { n: '\n', t: '\t', r: '\r' }[s[i]] ?? s[i]; } else cur += s[i];
      }
    } else if ((c === '\\' || c === '^') && continuation(i)) {
      i += continuation(i) - 1;
      if (inTok) { out.push(cur); cur = ''; inTok = false; } // as a space: `-H 'a'\` then `-d` on the next line
    } else if (/\s/.test(c)) {
      if (inTok) { out.push(cur); cur = ''; inTok = false; }
    } else if (c === '\\' && i + 1 < s.length) {
      inTok = true;
      cur += s[++i];
    } else {
      inTok = true;
      cur += c;
    }
  }
  if (inTok) out.push(cur);
  return out;
}

export function parseCurl(cmd) {
  const tokens = shellSplit(cmd.trim());
  if (!tokens.length || !/^curl(\.exe)?$/i.test(tokens[0])) throw new Error('That doesn\'t look like a cURL command (it should start with curl).');
  const ed = blankEd();
  ed.name = 'Imported from cURL';
  const data = [];
  const form = [];
  let method = '', url = '', getMode = false;
  const takesArg = new Set(['-o', '--output', '-w', '--write-out', '-m', '--max-time', '--connect-timeout', '--retry', '-x', '--proxy', '--cacert', '--cert', '--key', '-T', '--upload-file', '-r', '--range', '--limit-rate', '-c', '--cookie-jar', '--resolve', '--interface']);
  for (let i = 1; i < tokens.length; i++) {
    const tk = tokens[i];
    const next = () => { if (i + 1 >= tokens.length) throw new Error(`${tk} needs a value.`); return tokens[++i]; };
    const long = tk.match(/^(--[\w-]+)=(.*)$/);
    const flag = long ? long[1] : tk;
    const val = () => (long ? long[2] : next());
    if (flag === '-X' || flag === '--request') { method = val().toUpperCase(); if (!/^[A-Z]{1,16}$/.test(method)) throw new Error(`"${method}" isn't a valid HTTP method.`); }
    else if (/^-X[A-Z]+$/.test(tk)) method = tk.slice(2);
    else if (flag === '-H' || flag === '--header') {
      const hv = val();
      const c = hv.indexOf(':');
      if (c > 0) ed.headers.push({ key: hv.slice(0, c).trim(), value: hv.slice(c + 1).trim(), disabled: false });
    } else if (['-d', '--data', '--data-raw', '--data-binary', '--data-ascii'].includes(flag)) data.push(val());
    else if (flag === '--data-urlencode') { const v = val(); const eq = v.indexOf('='); data.push(eq === -1 ? encodeURIComponent(v) : `${v.slice(0, eq)}=${encodeURIComponent(v.slice(eq + 1))}`); }
    else if (flag === '--json') { data.push(val()); ed.headers.push({ key: 'Content-Type', value: 'application/json', disabled: false }, { key: 'Accept', value: 'application/json', disabled: false }); }
    else if (flag === '-F' || flag === '--form' || flag === '--form-string') {
      const v = val();
      const eq = v.indexOf('=');
      const key = eq === -1 ? v : v.slice(0, eq);
      const value = eq === -1 ? '' : v.slice(eq + 1);
      form.push(value.startsWith('@') && flag !== '--form-string'
        ? { key, value: '', type: 'file', src: value.slice(1).split(';')[0], disabled: false, file: null }
        : { key, value, type: 'text', src: '', disabled: false, file: null });
    } else if (flag === '-u' || flag === '--user') {
      const v = val();
      const c = v.indexOf(':');
      ed.auth = { type: 'basic', username: c === -1 ? v : v.slice(0, c), password: c === -1 ? '' : v.slice(c + 1) };
    } else if (flag === '-A' || flag === '--user-agent') ed.headers.push({ key: 'User-Agent', value: val(), disabled: false });
    else if (flag === '-e' || flag === '--referer') ed.headers.push({ key: 'Referer', value: val(), disabled: false });
    else if (flag === '-b' || flag === '--cookie') ed.headers.push({ key: 'Cookie', value: val(), disabled: false });
    else if (flag === '-G' || flag === '--get') getMode = true;
    else if (flag === '-I' || flag === '--head') method = 'HEAD';
    else if (flag === '--url') url = val();
    else if (takesArg.has(flag)) { if (!long) next(); }
    else if (tk.startsWith('-')) { /* -s, -L, -k, -v, --compressed, ...: no value */ }
    else if (!url) url = tk;
  }
  if (!url) throw new Error('No URL found in the cURL command.');
  const userinfo = /^([a-z][a-z0-9+.-]*:\/\/)([^/@?#]*)@/i.exec(url);
  if (userinfo) {
    const [user, ...rest] = userinfo[2].split(':');
    const dec = (x) => { try { return decodeURIComponent(x); } catch { return x; } };
    if (ed.auth.type !== 'basic') ed.auth = { type: 'basic', username: dec(user), password: dec(rest.join(':')) };
    url = userinfo[1] + url.slice(userinfo[0].length);
  }
  if (getMode && data.length) { url += (url.includes('?') ? '&' : '?') + data.join('&'); data.length = 0; }
  ed.method = method || (data.length || form.length ? 'POST' : 'GET');
  ed.url = url;
  ed.params = parseQuery(url);
  if (form.length) { ed.body.mode = 'formdata'; ed.body.formdata = form; }
  else if (data.length) {
    const text = data.join('&');
    const ctHeader = ed.headers.find((x) => x.key.toLowerCase() === 'content-type');
    let json = false;
    try { JSON.parse(text); json = true; } catch { /* not JSON */ }
    if (json) { ed.body.mode = 'raw'; ed.body.lang = 'json'; ed.body.raw = JSON.stringify(JSON.parse(text), null, 2); }
    else if ((!ctHeader || /urlencoded/i.test(ctHeader.value)) && /^[^=&\s]+=[^&]*(&[^=&\s]+=[^&]*)*$/.test(text)) {
      ed.body.mode = 'urlencoded';
      ed.body.urlencoded = text.split('&').map((p) => { const eq = p.indexOf('='); const dec = (x) => { try { return decodeURIComponent(x.replace(/\+/g, ' ')); } catch { return x; } }; return { key: dec(p.slice(0, eq)), value: dec(p.slice(eq + 1)), disabled: false }; });
      if (ctHeader) ed.headers.splice(ed.headers.indexOf(ctHeader), 1);
    } else { ed.body.mode = 'raw'; ed.body.lang = 'text'; ed.body.raw = text; }
  }
  try { ed.name = `${ed.method} ${new URL(url.includes('://') ? url : `http://${url}`).pathname}`; } catch { /* keep default */ }
  return ed;
}
