// Collection docs: preview the generated page, download it, or (local mode) save it into the data folder's docs/ for
// GitHub Pages. The page itself comes from docs-gen.js.
import { download, h } from './dom.js';
import { toast, ui } from './ui.js';
import { backend, state } from './state.js';
import { api } from './storage.js';
import { openDialog } from './dialog.js';
import { withCol } from './sidebar.js';
import { collectionDocsHtml } from './docs-gen.js';

export async function openDocs(cid) {
  const col = await withCol(cid);
  const name = (col.info && col.info.name) || 'API';
  const html = collectionDocsHtml(col, { generated: new Date().toLocaleDateString() });
  const file = `${name.replace(/[^\w.-]+/g, '-').replace(/^-+|-+$/g, '') || 'api'}-docs.html`;
  // the preview runs nothing: a sandboxed frame with no scripts, and the page's own policy allows only its inline styles
  const frame = h('iframe', { class: 'preview tall themed', title: `Docs of ${name}`, sandbox: '', srcdoc: html });
  const local = backend.mode === 'local';
  openDialog({
    title: `Docs: ${name}`, full: true, tall: true,
    body: [
      ui.hint(`One HTML page with every request, its parameters, headers, body, a cURL line and saved examples. Secret-looking values (tokens, passwords, API keys, cookies) are left out.${local ? ' Save it into the data folder, commit it, and turn on GitHub Pages for the docs folder to publish it.' : ''}`),
      frame,
    ],
    buttons: [
      { label: 'Download', onClick: () => { download(file, html, 'text/html'); toast('Docs downloaded', 'ok'); return false; } },
      local ? { label: 'Save to docs/ in the data folder', primary: true, onClick: async () => {
        try { const r = await api('POST', '/api/docs/save', { name, html }); toast(`Saved ${r.path}: commit it in Changes`, 'ok'); } catch (e) { toast(e.message, 'err'); }
        return false;
      } } : null,
    ].filter(Boolean),
  });
}
