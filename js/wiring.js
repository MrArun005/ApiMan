// Event wiring for the editor and the app chrome.
import { anyDialogOpen } from './dialog.js';
import { $, $$, isPhone, MOD } from './dom.js';
import { debounce } from './util.js';
import { toast } from './ui.js';
import { backend, saveSettings, state } from './state.js';
import { applyTheme, effectiveTheme, fitWindowChrome, fitZoomButton, windowButtonClick, zoomWindow } from './appearance.js';
import { parseQuery, syncPathVars } from './model.js';
import { refreshEnvironments, setActiveEnv } from './data.js';
import { cur, markDirty, newTab, openTab, setSide, toggleSidebar, writeTabs } from './tabs.js';
import { labelWithFolder, newCollection, renderSidebar, withCol } from './sidebar.js';
import { hideMenu, showMenu } from './menus.js';
import {
  SNIPPETS, renderBody, renderCounts, renderEditor, renderParams, renderResolved, renderScripts, renderTabs,
  scriptEditor, switchPane
} from './editor.js';
import { closeFind, openFind, prettyJson, renderMarkdown, renderResponse, runFind, stepFind, toggleFoldResponse } from './response.js';
import { saveBody } from './diff-view.js';
import { save, saveExample, send, tryDemo } from './actions.js';
import { showAutomation } from './automation.js';
import { editEnvironment, peekVariables } from './doc-dialogs.js';
import { importFiles, openImport } from './importer.js';
import { parseCurl } from './curl.js';
import { openCode } from './code-dialog.js';
import { openRunner } from './runner.js';
import { openSettings } from './settings.js';
import { setSection } from './git-ui.js';
import { openPalette } from './palette.js';
import { changeDataFolder, pickFolder } from './folder.js';
import { openRepo } from './hosting-ui.js';

// =====================================================================================================
// Wiring
// =====================================================================================================
/** Unsaved requests named after their method and path ("GET /anything", from a cURL import or the default) keep
 *  that name in step with the URL; a name you typed yourself is never touched. */
function autoTitle(t) {
  if (!t || t.cid) return;
  const name = t.ed.name || '';
  if (name && name !== 'Untitled request' && !/^[A-Z]{1,16} \/\S*$/.test(name)) return;
  let path = '/';
  try { path = new URL(t.ed.url.includes('://') ? t.ed.url : `http://${t.ed.url}`).pathname; } catch { return; }
  t.ed.name = `${t.ed.method} ${decodeURIComponent(path)}`;
  if ($('#reqName') && document.activeElement !== $('#reqName')) $('#reqName').value = t.ed.name;
  renderTabs();
}
export function bindEditor() {
  const ed = () => cur().ed;
  $('#reqName').addEventListener('input', (e) => { ed().name = e.target.value; markDirty(); renderTabs(); });
  $('#method').addEventListener('change', (e) => { ed().method = e.target.value; $('#reqbar').dataset.method = e.target.value; autoTitle(cur()); markDirty(); renderTabs(); if (cur().reqTab === 'body') renderBody(); });
  $('#url').addEventListener('input', (e) => {
    const t = cur();
    t.ed.url = e.target.value;
    autoTitle(t);
    t.ed.params = [...parseQuery(t.ed.url), ...t.ed.params.filter((p) => p.disabled)];
    t.ed.pathVars = syncPathVars(t.ed.url, t.ed.pathVars || []);
    if (t.reqTab === 'params') renderParams();
    renderResolved();
    renderCounts();
    markDirty();
  });
  ['scroll', 'keyup', 'click', 'select', 'focus', 'input'].forEach((ev) => $('#url').addEventListener(ev, () => { $('#urlHl').scrollLeft = $('#url').scrollLeft; }));
  $('#url').addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.metaKey && !e.ctrlKey) { e.preventDefault(); send(); } }); // Cmd/Ctrl+Enter is the global shortcut
  $('#url').addEventListener('paste', (e) => {
    const text = e.clipboardData.getData('text');
    if (/^\s*curl\s/i.test(text)) {
      e.preventDefault();
      try {
        const parsed = parseCurl(text);
        const t = cur();
        Object.assign(t.ed, { method: parsed.method, url: parsed.url, params: parsed.params, headers: parsed.headers, body: parsed.body,
          ...(parsed.auth.type !== 'inherit' ? { auth: parsed.auth } : {}),
          name: t.ed.name === 'Untitled request' ? parsed.name : t.ed.name,
          pathVars: syncPathVars(parsed.url, t.ed.pathVars || []) });
        markDirty();
        renderEditor();
        toast('Filled in from the pasted cURL command');
      } catch (err) { toast(err.message, 'err'); }
    }
  });
  $('#btnSend').addEventListener('click', send);
  $('#btnSave').addEventListener('click', () => save().catch((e) => toast(e.message, 'err')));
  $('#btnCode').addEventListener('click', openCode);
  $('#reqTabs').addEventListener('click', (e) => {
    const b = e.target.closest('.tab');
    if (!b) return;
    cur().reqTab = b.dataset.tab;
    switchPane('#reqTabs', b.dataset.tab);
    if (b.dataset.tab === 'params') renderParams(); // the URL may have changed the params while hidden
  });
  $('#respTabs').addEventListener('click', (e) => {
    const b = e.target.closest('.tab');
    if (!b) return;
    cur().respTab = b.dataset.tab;
    switchPane('#respTabs', b.dataset.tab);
  });
  $('#respTools').addEventListener('click', (e) => {
    const b = e.target.closest('.seg-btn');
    if (!b) return;
    if (b.getAttribute('aria-disabled') === 'true') { toast(b.title); return; } // reachable by keyboard, says why
    cur().bodyView = b.dataset.view;
    renderResponse();
  });
  $('#btnCopyBody').addEventListener('click', () => {
    const res = cur() && cur().out && cur().out.res;
    if (!res || res.binary) return;
    let text = res.body;
    const shown = $('#respTools .seg-btn.on')?.dataset.view || 'pretty';
    if (shown !== 'raw') { try { JSON.parse(text); text = prettyJson(text, Number(state.settings.tabSize) || 2); } catch { /* not JSON: exact text */ } } // Raw: exact bytes
    const btn = $('#btnCopyBody'), lbl = btn.querySelector('.lbl');
    navigator.clipboard.writeText(text).then(() => { // confirm where you clicked
      btn.classList.add('done'); if (lbl) lbl.textContent = 'Copied'; btn.setAttribute('aria-label', 'Copied');
      clearTimeout(btn.doneTimer); btn.doneTimer = setTimeout(() => { btn.classList.remove('done'); if (lbl) lbl.textContent = 'Copy'; btn.setAttribute('aria-label', 'Copy'); }, 1500);
    }, () => toast('Copy failed', 'err'));
  });
  $('#btnSaveBody').addEventListener('click', saveBody);
  $('#btnSaveExample').addEventListener('click', () => saveExample().catch((e) => toast(e.message, 'err')));
  $('#btnFindBody').addEventListener('click', () => openFind());
  $('#btnFoldBody').addEventListener('click', toggleFoldResponse);
  $('#findInput').addEventListener('input', () => runFind(0));
  $('#findInput').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); stepFind(e.shiftKey ? -1 : 1); }
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeFind(); }
  });
  $('#findPrev').addEventListener('click', () => stepFind(-1));
  $('#findNext').addEventListener('click', () => stepFind(1));
  $('#findCase').addEventListener('click', (e) => { e.currentTarget.setAttribute('aria-pressed', String(e.currentTarget.getAttribute('aria-pressed') !== 'true')); runFind(0); });
  $('#findClose').addEventListener('click', closeFind);
  $$('#editor [data-script]').forEach((c) => c.addEventListener('click', () => { cur().scriptKind = c.dataset.script; renderScripts(); }));

  $('#btnSnippets').addEventListener('click', (e) => {
    const t = cur();
    showMenu(e.currentTarget, SNIPPETS[t.scriptKind].map(([label, code]) => ({ label, onClick: () => {
      const tt = cur();
      const key = tt.scriptKind === 'pre' ? 'pre' : 'test';
      tt.ed[key] = tt.ed[key] ? `${tt.ed[key].replace(/\s*$/, '')}\n\n${code}\n` : `${code}\n`;
      renderScripts();
      renderCounts();
      markDirty();
      if (scriptEditor && scriptEditor.cm) { scriptEditor.cm.focus(); scriptEditor.cm.setCursor(scriptEditor.cm.lineCount(), 0); }
    } })));
  });
  $('#docsText').addEventListener('input', (e) => { cur().ed.docs = e.target.value; markDirty(); });
  $$('[data-docs]').forEach((b) => b.addEventListener('click', () => {
    const preview = b.dataset.docs === 'preview';
    $$('[data-docs]').forEach((x) => { x.classList.toggle('on', x === b); x.setAttribute('aria-checked', String(x === b)); });
    $('#docsText').hidden = preview;
    $('#docsPreview').hidden = !preview;
    if (preview) $('#docsPreview').replaceChildren(...renderMarkdown(cur().ed.docs));
  }));
}

export function bindChrome() {
  $$('.side .seg-btn').forEach((b) => b.addEventListener('click', async () => {
    state.view = b.dataset.view;
    if (state.view === 'environments') await refreshEnvironments().catch(() => {});
    renderSidebar();
  }));
  $('#search').addEventListener('input', debounce(async (e) => {
    state.filter = e.target.value.trim().toLowerCase();
    if (state.filter && state.view === 'collections') await Promise.all(state.colList.map((c) => withCol(c.id).catch(() => {})));
    renderSidebar();
  }, 120));
  $('#btnNew').addEventListener('click', (e) => showMenu(e.currentTarget, [
    { label: 'Request', icon: 'requests', onClick: () => openTab(newTab()) },
    { label: 'Collection', icon: 'folder', onClick: () => newCollection().catch((err) => toast(err.message, 'err')) },
    { label: 'Environment', icon: 'layers', onClick: () => editEnvironment(null) },
    { label: 'Request from cURL', icon: 'terminal', onClick: () => openImport('curl') },
    '-',
    { label: 'Import…', icon: 'upload', onClick: () => openImport() },
  ]));
  // The rail: Requests (shows or hides the sidebar), the collection runner, and in local mode Automation
  $('#railRequests').addEventListener('click', () => {
    if ((document.documentElement.dataset.section || 'requests') !== 'requests') { setSection('requests'); return; }
    if (isPhone()) setSide(!$('.app').classList.contains('side-open')); else toggleSidebar();
  });
  $('#btnRunner').addEventListener('click', () => openRunner(cur() && cur().cid, null));
  $('#railAutomation').addEventListener('click', () => setSection('automation'));
  $('#railMocks').addEventListener('click', () => setSection('mocks'));
  $('#railDocs').addEventListener('click', () => setSection('docs'));
  document.addEventListener('apiman:section', (e) => setSection(e.detail)); // Run → Automation and the palette
  $('#btnSearch').addEventListener('click', () => openPalette());
  $('#btnWorkspace').addEventListener('click', () => openSettings());
  $('#searchKey').textContent = `${MOD} K`;
  $('#saveKey').textContent = `${MOD} S`;
  $('#btnSettings').addEventListener('click', () => openSettings());
  $('#btnTheme').addEventListener('click', () => {
    state.settings.theme = effectiveTheme() === 'dark' ? 'light' : 'dark';
    saveSettings();
    applyTheme();
  });
  $('#envSelect').addEventListener('change', (e) => {
    if (e.target.value === '__new') { e.target.value = state.activeEnv || ''; editEnvironment(null); return; }
    setActiveEnv(e.target.value);
    if (state.view === 'environments') renderSidebar();
  });
  $('#btnEnvPeek').addEventListener('click', (e) => peekVariables(e.currentTarget));
  $('#envBtn').addEventListener('click', (e) => {
    const pick = (id) => { const sel = $('#envSelect'); sel.value = id; sel.dispatchEvent(new Event('change')); };
    showMenu(e.currentTarget, [
      { label: 'No environment', current: !state.activeEnv, onClick: () => pick('') },
      ...state.envList.map((env) => ({ label: labelWithFolder(env), current: env.id === state.activeEnv, onClick: () => pick(env.id) })),
      '-',
      { label: 'New environment…', onClick: () => pick('__new') },
    ]);
  });
  $('#welcome').addEventListener('click', (e) => {
    const act = e.target.closest('[data-act]');
    if (!act) return;
    if (act.dataset.act === 'new-request') openTab(newTab());
    if (act.dataset.act === 'import') openImport();
    if (act.dataset.act === 'import-curl') openImport('curl');
    if (act.dataset.act === 'automation') showAutomation();
    if (act.dataset.act === 'demo') tryDemo().catch((err) => toast(err.message, 'err'));
    if (act.dataset.act === 'runner') openRunner(null, null);
    if (act.dataset.act === 'open-repo') openRepo();
    if (act.dataset.act === 'folder') {
      if (backend && backend.mode === 'local') changeDataFolder().catch((err) => toast(err.message, 'err'));
      else pickFolder().catch((err) => err.name !== 'AbortError' && toast(err.message, 'err'));
    }
  });

  document.addEventListener('keydown', (e) => {
    const mod = e.metaKey || e.ctrlKey;
    if (e.key === 'Escape' && !$('#popover').hidden) { hideMenu(); return; }
    if (anyDialogOpen()) return; // never send/save the request behind a dialog
    if (mod && e.key === 'Enter') { e.preventDefault(); if (cur()) send(); return; }
    if (mod && e.key.toLowerCase() === 's') { e.preventDefault(); if (cur()) save().catch((err) => toast(err.message, 'err')); return; }
    if (mod && e.key.toLowerCase() === 'b') { e.preventDefault(); toggleSidebar(); return; }
    if (mod && e.key.toLowerCase() === 'k') { e.preventDefault(); openPalette(); return; }
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName);
    if (!typing && e.key === '/') { e.preventDefault(); $('#search').focus(); }
  });
  // Unsaved edits are kept and restored. Write synchronously: a debounced write never runs once the page unloads.
  window.addEventListener('pagehide', writeTabs);
  window.addEventListener('beforeunload', writeTabs);
  document.addEventListener('dragover', (e) => { if ([...e.dataTransfer.types].includes('Files')) e.preventDefault(); });
  document.addEventListener('drop', (e) => {
    if (e.target.closest('dialog') || e.target.closest('input[type=file]')) return;
    const files = [...e.dataTransfer.files].filter((f) => /\.(json|ya?ml)$/i.test(f.name));
    if (files.length) { e.preventDefault(); importFiles(files); }
  });
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', applyTheme);
  window.addEventListener('pywebviewready', fitWindowChrome); // the desktop app's bridge is ready: fit its title bar
  $('.top').addEventListener('dblclick', zoomWindow);
  document.addEventListener('click', windowButtonClick, true);
  window.addEventListener('resize', debounce(fitZoomButton, 150)); // once the window's new size has settled
}
