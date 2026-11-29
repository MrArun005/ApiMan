// The report builder (Automation → Reports → Build a report): a report designed from options (runs, sections, the tests
// table's columns, filters, grouping, sort, page), previewed here and saved in any format. Templates are kept with the
// workspace. Every choice is an option with a limit (run-reports.js BUILDER_LIMITS), so no report gets heavy.
import { download, h } from './dom.js';
import { toast, ui } from './ui.js';
import { ls } from './state.js';
import { showMenu } from './menus.js';
import { BUILDER_COLUMNS, BUILDER_LIMITS, BUILDER_SECTIONS, FORMATS, cleanSpec, customReportDef, defaultSpec, exportReport, specRunCount } from './run-reports.js';

const TEMPLATES = 'apiman:reportTemplates';
const MAX_TEMPLATES = 20;
const templates = () => (ls.get(TEMPLATES, []) || []).filter((t) => t && typeof t.name === 'string').map((t) => ({ name: t.name, spec: cleanSpec(t.spec) }));

/** The builder in container. getRuns(n): the project's newest n finished runs as [{ meta, events }]. back(): to the list. */
export function openBuilder({ container, projectName, getRuns, back, startFrom = null }) {
  let spec = cleanSpec(startFrom ? startFrom.spec : defaultSpec());
  let templateName = startFrom ? startFrom.name : '';
  const preview = h('div');
  const chk = (label, on, onChange) => ui.check({ label, checked: on, onChange: (e) => onChange(e.target.checked) });
  const set = (k) => (v) => { spec[k] = v; draw(); };
  const toggle = (k, key) => (on) => { spec[k] = on ? [...new Set([...spec[k], key])] : spec[k].filter((x) => x !== key); };
  const titleIn = ui.input({ value: spec.title, placeholder: `${projectName} report`, 'aria-label': 'Report title', onInput: (e) => { spec.title = e.target.value; } });
  const suiteIn = ui.input({ value: spec.suite, placeholder: 'any', 'aria-label': 'Suite contains', onInput: (e) => { spec.suite = e.target.value; } });
  const tagIn = ui.input({ value: spec.tag, placeholder: 'any', 'aria-label': 'Tag', onInput: (e) => { spec.tag = e.target.value; } });
  const sel = (opts, k, label) => ui.select(opts, { value: String(spec[k]), 'aria-label': label, onChange: (e) => { spec[k] = /^\d+$/.test(e.target.value) ? Number(e.target.value) : e.target.value; draw(); } });
  const form = h('div');

  async function make(format, show) {
    const n = specRunCount(spec);
    toast(show ? 'Making the preview…' : `Making the ${FORMATS.find((f) => f.key === format).label} report…`, 'muted');
    const runs = await getRuns(n);
    if (!runs.length) { toast('No runs yet: run the project first.', 'warn'); return; }
    const def = customReportDef(spec, runs, projectName);
    const { data, type, ext } = await exportReport(def, show ? 'html' : format, location.href);
    if (show) { preview.replaceChildren(h('iframe', { class: 'preview tall themed', sandbox: 'allow-scripts', srcdoc: data, title: 'Report preview' })); return; }
    download(`${(spec.title || `${projectName} report`).replace(/[^\w.-]+/g, '-')}.${ext}`, new Blob([data], { type }));
    toast('Report saved', 'ok');
  }
  function saveTemplate() {
    const name = (spec.title || templateName || `${projectName} report`).trim().slice(0, 80);
    const list = templates().filter((t) => t.name !== name);
    if (list.length >= MAX_TEMPLATES) { toast(`At most ${MAX_TEMPLATES} templates: delete one first.`, 'warn'); return; }
    ls.set(TEMPLATES, [{ name, spec: cleanSpec(spec) }, ...list]);
    templateName = name;
    toast(`Template "${name}" saved: it's under Templates on every project`, 'ok');
    draw();
  }
  function draw() {
    const many = spec.runs === 'n';
    form.replaceChildren(
      ui.pageHead({ title: 'Report builder', sub: templateName ? `Template: ${templateName}` : 'Choose what goes in, preview it, save it in any format',
        back: ui.button({ label: '‹ All reports', variant: 'ghost', size: 'small', onClick: back }),
        actions: [
          ui.button({ label: 'Save as template', variant: 'ghost', onClick: saveTemplate }),
          templateName ? ui.button({ label: 'Delete template', variant: 'ghost', onClick: () => { ls.set(TEMPLATES, templates().filter((t) => t.name !== templateName)); toast(`Deleted "${templateName}"`, 'muted'); templateName = ''; draw(); } }) : null,
          ui.button({ label: 'Download', icon: 'download', 'aria-haspopup': 'menu', onClick: (e) => showMenu(e.currentTarget, FORMATS.map((f) => ({ label: f.label, onClick: () => make(f.key, false).catch((err) => toast(err.message, 'err')) }))) }),
          ui.button({ label: 'Preview', icon: 'eye', onClick: () => make('html', true).catch((e) => toast(e.message, 'err')) })] }),
      ui.panelsEven(
        ui.panel({ title: 'What goes in', body: h('div', null,
          ui.field('Title', titleIn),
          ui.field('Runs', h('div', { class: 'field-row' }, ui.seg([['last', 'Last run'], ['two', 'Last two'], ['n', 'Last runs']], spec.runs, set('runs'), { label: 'Runs' }),
            many ? sel([['5', '5 runs'], ['10', '10 runs'], ['20', '20 runs'], ['30', '30 runs']], 'n', 'How many runs') : null),
            { hint: `At most ${BUILDER_LIMITS.runs} runs.` }),
          ui.sectionHead('Sections', 'in this order', null),
          h('div', { class: 'grid-3' }, ...BUILDER_SECTIONS.map(([k, label]) => chk(label, spec.sections.includes(k), toggle('sections', k))))) }),
        ui.panel({ title: 'Tests table', body: h('div', null,
          ui.sectionHead('Columns', null, null),
          h('div', { class: 'grid-3' }, ...BUILDER_COLUMNS.map(([k, label]) => chk(label, spec.columns.includes(k), toggle('columns', k)))),
          h('div', { class: 'grid-3' },
            ui.field('Result', sel([['all', 'All'], ['failed', 'Failed'], ['passed', 'Passed'], ['skipped', 'Skipped']], 'result', 'Result')),
            ui.field('Suite contains', suiteIn), ui.field('Tag', tagIn)),
          h('div', { class: 'grid-3' },
            ui.field('Group by', sel([['none', 'Nothing'], ['suite', 'Suite'], ['status', 'Result'], ['run', 'Run']], 'groupBy', 'Group by')),
            ui.field('Sort', sel([['order', 'As run'], ['slowest', 'Slowest first'], ['name', 'Name'], ['status', 'Result']], 'sort', 'Sort')),
            ui.field('Rows at most', sel([['100', '100'], ['500', '500'], ['1000', '1,000'], ['5000', '5,000']], 'rows', 'Rows at most'), { hint: 'Per table, so a big run stays quick.' })),
          ui.sectionHead('Page', null, null),
          h('div', { class: 'grid-2' },
            ui.field('Size', ui.seg([['A4', 'A4'], ['Letter', 'Letter']], spec.size, set('size'), { label: 'Page size' })),
            ui.field('Orientation', ui.seg([['landscape', 'Landscape'], ['portrait', 'Portrait']], spec.orientation, set('orientation'), { label: 'Orientation' })))) })),
      preview);
  }
  draw();
  container.replaceChildren(form);
}

/** The saved templates, for the Reports tab's Templates menu. */
export const reportTemplates = templates;
