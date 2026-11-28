// Runner iteration data: CSV/JSON data files into rows.
// Pure: no DOM, and it imports only pure modules (tests/js loads it in Node).
// ---------- runner: iteration data (data files) ----------
export const DATA_ROWS_MAX = 100000; // iterations a data file may drive (as `server.py run -d` allows)
export const DATA_FILE_MAX = 20 * 1024 * 1024;
export const STEP_MAX = 10000; // requests per run beyond a plain run's count: pm.execution.setNextRequest loops end here

/** A data row as {{variable}} values: strings, like every other scope. */
export function dataRowVars(row) {
  if (!row || typeof row !== 'object') return {};
  return Object.fromEntries(Object.entries(row).map(([k, v]) => [k, v == null ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v)]));
}

/** RFC 4180 CSV: a header row, then one row per iteration. Quoted values may hold commas, quotes ("") and line breaks. */
function parseCsv(text) {
  text = String(text).replace(/^\uFEFF/, '');
  const records = []; // { line, cells }
  let cells = [], cell = '', quoted = false, wasQuoted = false, line = 1, start = 1;
  const endCell = () => { cells.push(cell); cell = ''; wasQuoted = false; };
  const endRow = () => { endCell(); if (!(cells.length === 1 && cells[0] === '' )) records.push({ line: start, cells }); cells = []; };
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"') { if (text[i + 1] === '"') { cell += '"'; i++; } else quoted = false; }
      else { if (c === '\n') line++; cell += c; }
      continue;
    }
    if (c === '"' && cell === '' && !wasQuoted) { quoted = true; wasQuoted = true; continue; }
    if (c === '"') throw new Error(`Line ${line}: a quote inside a value that isn't quoted. Put the value in quotes and double the quote ("").`);
    if (wasQuoted && c !== ',' && c !== '\r' && c !== '\n') throw new Error(`Line ${line}: text after a closing quote. Put the whole value in quotes.`);
    if (c === ',') { endCell(); continue; }
    if (c === '\r' || c === '\n') { if (c === '\r' && text[i + 1] === '\n') i++; endRow(); line++; start = line; continue; }
    cell += c;
  }
  if (quoted) throw new Error(`Line ${start}: a quoted value is never closed.`);
  if (cell !== '' || cells.length || wasQuoted) endRow();
  if (!records.length) throw new Error('The file is empty.');
  const columns = records[0].cells.map((x) => x.trim());
  columns.forEach((c, i) => {
    if (!c) throw new Error(`The header row (line ${records[0].line}) has an empty column name (column ${i + 1}).`);
    if (columns.indexOf(c) !== i) throw new Error(`The header row has the column "${c}" twice.`);
  });
  const rows = records.slice(1).map(({ line: ln, cells: cs }) => {
    if (cs.length !== columns.length) throw new Error(`Line ${ln} has ${cs.length} value${cs.length === 1 ? '' : 's'}, but the header has ${columns.length} column${columns.length === 1 ? '' : 's'}.`);
    return Object.fromEntries(columns.map((c, i) => [c, cs[i]]));
  });
  return { rows, columns };
}

/** Checks rows (from a JSON file, or sent by `server.py run`): an array of flat objects. */
export function normalizeDataRows(data) {
  if (!Array.isArray(data)) throw new Error('A JSON data file must hold an array of objects, one per iteration: [{ "id": 1 }, { "id": 2 }].');
  const columns = [];
  const rows = data.map((row, i) => {
    if (!row || typeof row !== 'object' || Array.isArray(row)) throw new Error(`Item ${i + 1} isn't an object. Each item is one iteration: { "column": value, … }.`);
    for (const [k, v] of Object.entries(row)) {
      if (v && typeof v === 'object') throw new Error(`Item ${i + 1}, "${k}": nested objects and lists aren't supported. Use flat values (text, numbers, true/false, null).`);
      if (!columns.includes(k)) columns.push(k);
    }
    return { ...row };
  });
  return { rows, columns };
}

/** A data file's text → { rows, columns, format }. CSV or JSON, by extension, else by content. Throws a readable error. */
export function parseIterationData(text, filename = '') {
  const t = String(text).replace(/^\uFEFF/, '');
  const ext = (String(filename).match(/\.([a-z0-9]+)$/i) || [])[1];
  const isJson = ext ? ext.toLowerCase() === 'json' : /^\s*\[/.test(t);
  let out;
  if (isJson) {
    let data;
    try { data = JSON.parse(t); } catch (e) { throw new Error(`Not valid JSON: ${e.message}`); }
    out = { ...normalizeDataRows(data), format: 'JSON' };
  } else out = { ...parseCsv(t), format: 'CSV' };
  if (!out.rows.length) throw new Error(isJson ? 'The list is empty: add one object per iteration.' : 'There is a header row but no data rows.');
  if (out.rows.length > DATA_ROWS_MAX) throw new Error(`${out.rows.length} rows is more than a run can take (${DATA_ROWS_MAX}).`);
  return out;
}
export function dataSummary(d) {
  const cols = d.columns.length > 8 ? `${d.columns.slice(0, 8).join(', ')} and ${d.columns.length - 8} more` : d.columns.join(', ');
  return `${d.rows.length} row${d.rows.length === 1 ? '' : 's'} · columns: ${cols || 'none'}`;
}
