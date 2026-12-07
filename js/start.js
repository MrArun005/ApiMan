// Start-up: choose the backend, load data, restore tabs.
import { $, $$, h, icon, isPhone, refreshEditors } from './dom.js';
import { isLocalHost } from './util.js';
import { toast, ui } from './ui.js';
import { backend, setBackend, state, workspace } from './state.js';
import { applyAppearance, applyTheme } from './appearance.js';
import { api, idbHandle, makeBackend } from './storage.js';
import { askDataFolder, pickFolder, useFolder, watchDataFolder } from './folder.js';
import { refreshCollections, refreshEnvironments } from './data.js';
import { closeTab, newTab, openTab, restoreTabs, setSide, toggleSidebar } from './tabs.js';
import { folderOf, openCategory, renderSidebar } from './sidebar.js';
import { fitTabs, hideMenu, showMenu } from './menus.js';
import { renderAll } from './editor.js';
import { closeFind, openFind } from './response.js';
import { anyDialogOpen, closeDialog, initDialog, topDialog } from './dialog.js';
import { mountAutomation } from './automation.js';
import { renderDocs, renderMocks } from './tool-sections.js';
import { renderEnvPicker } from './doc-dialogs.js';
import { headlessRun } from './runner.js';
import { bindChrome, bindEditor } from './wiring.js';
import { initResizers } from './resizers.js';
import { initGitUi, sectionHooks, setSection } from './git-ui.js';
import { initHosting } from './hosting-ui.js';
import { initUpdates } from './update-ui.js';
import { initApprovals } from './ai-ui.js';
import { initTooltips } from './tooltip.js';
import { refreshMocks } from './mock-ui.js';

// =====================================================================================================
// Start
// =====================================================================================================

export async function start() {
  applyTheme();
  initResizers();
  applyAppearance();
  bindEditor();
  bindChrome();
  $('#btnSide').addEventListener('click', () => (isPhone() ? setSide(!$('.app').classList.contains('side-open')) : toggleSidebar()));
  $$('.pane-max').forEach((b) => b.addEventListener('click', () => {
    const split = $('.split');
    const on = split.dataset.max === b.dataset.max;
    if (on) delete split.dataset.max; else split.dataset.max = b.dataset.max;
    $$('.pane-max').forEach((x) => { x.setAttribute('aria-pressed', String(!on && x === b)); x.title = !on && x === b ? 'Restore both panes' : `Maximise the ${x.dataset.max === 'req' ? 'request' : 'response'} pane`; });
    refreshEditors(document);
  }));
  // The response row measures itself: if tabs + status + button don't fit, the status gets its own line, so no tab is hidden.
  const respRow = $('#respTabs');
  const fitResp = () => {
    // One row, degrading in a fixed order: actions become icons, then drop the reason text ("OK"), then the
    // view toggle keeps only the active view (others in its More menu). Only then does the bar wrap.
    const seg = respRow.querySelector('.seg'), meta = $('#respStatus'), alt = $('#respMetaAlt'), tools = $('#respTools');
    const view = tools.querySelector(':scope > .seg');
    alt.replaceChildren(...[...meta.children].map((el) => el.cloneNode(true)));
    tools.classList.remove('wrap', 'icons', 'no-reason', 'squeeze', 'no-size', 'no-time');
    view.querySelectorAll('.ovf').forEach((b) => b.classList.remove('ovf'));
    const over = () => { // anything past the content edge (into the padding) counts as overflow
      const edge = tools.getBoundingClientRect().right - parseFloat(getComputedStyle(tools).paddingRight) + 0.5;
      return tools.scrollWidth > tools.clientWidth + 1 || [...tools.querySelectorAll(':scope > *, .tool-group > *')].some((el) => el.getClientRects().length && el.getBoundingClientRect().right > edge);
    };
    for (const step of ['icons', 'no-reason', 'no-size', 'no-time']) if (over()) tools.classList.add(step); // the status keeps its words longest
    if (over()) { tools.classList.add('squeeze'); fitTabs(view); tools.classList.remove('squeeze'); } // last: hide extra views, keep the rest whole
    else fitTabs(view);
    if (over()) tools.classList.add('wrap');
    fitTabs(seg);
  };
  // Toolbar actions carry an icon and a label; the label is also their accessible name when only the icon shows.
  [['#btnFoldBody', 'foldAll'], ['#btnFindBody', 'search'], ['#btnCopyBody', 'copy'], ['#btnSaveBody', 'download'], ['#btnSaveExample', 'plus']].forEach(([sel, name]) => {
    const b = $(sel), text = b.textContent.trim();
    b.setAttribute('aria-label', text);
    b.replaceChildren(icon(name), h('span', { class: 'lbl' }, text));
  });
  fitTabs.resp = fitResp;
  new ResizeObserver(fitResp).observe(respRow);
  { let w = 0; new ResizeObserver(() => { const nw = $('#respTools').clientWidth; if (nw !== w) { w = nw; requestAnimationFrame(fitResp); } }).observe($('#respTools')); }
  new MutationObserver(fitResp).observe($('#respStatus'), { childList: true, subtree: true, characterData: true });
  // Tab rows that don't fit fade at whichever edge has more tabs (and scroll), so no tab is ever silently cut off.
  const watchOverflow = (el) => {
    const update = () => {
      const over = el.scrollWidth > el.clientWidth + 1;
      el.classList.toggle('fade-right', over && el.scrollLeft + el.clientWidth < el.scrollWidth - 1);
      el.classList.toggle('fade-left', over && el.scrollLeft > 1);
    };
    new ResizeObserver(update).observe(el);
    el.addEventListener('scroll', update, { passive: true });
    update();
  };
  ['#reqTabs > .seg', '#respTabs > .seg', '.side .seg.block'].forEach((sel) => watchOverflow($(sel)));
  { const sideSeg = $('.side .seg.block'); const run = () => requestAnimationFrame(() => fitTabs(sideSeg));
    new ResizeObserver(run).observe(sideSeg.parentElement); new MutationObserver(run).observe(sideSeg, { subtree: true, attributes: true, attributeFilter: ['aria-selected'] }); }
  // Request tab row and the request sub-tab rows (body type, auth type...) collapse into a More menu.
  [$('#reqTabs > .seg'), ...$$('.req-col .pane-tools > .seg')].forEach((seg) => {
    const run = () => requestAnimationFrame(() => fitTabs(seg));
    new ResizeObserver(run).observe(seg.parentElement);
    new MutationObserver(run).observe(seg, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ['aria-selected', 'aria-checked'] });
    run();
  });
  new MutationObserver(() => requestAnimationFrame(fitResp)).observe($('#respTabs > .seg'), { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ['aria-selected'] });
  $$('.pane-tools .seg').forEach(watchOverflow);
  new MutationObserver(() => {
    const rows = $$('#sideBody .row');
    const keep = rows.find((r) => r.dataset.key && r.dataset.key === state.focusKey) || rows.find((r) => r.classList.contains('on')) || rows[0];
    rows.forEach((r) => { if (r.tabIndex !== (r === keep ? 0 : -1)) r.tabIndex = r === keep ? 0 : -1; });
  }).observe($('#sideBody'), { childList: true, subtree: true });
  // Sidebar tree keyboard: Up/Down move, Right/Left open/close, Space activates (Enter is handled per row).
  $('#sideBody').addEventListener('focusin', (e) => {
    const row = e.target.closest('.row');
    if (!row) return;
    state.focusKey = row.dataset.key;
    $$('#sideBody .row').forEach((r) => { r.tabIndex = r === row ? 0 : -1; });
  });
  $('#sideBody').addEventListener('keydown', (e) => {
    const row = e.target.closest('.row');
    if (!row || e.target !== row) return;
    const rows = $$('#sideBody .row');
    const i = rows.indexOf(row);
    const level = Number(row.getAttribute('aria-level') || 0);
    const expanded = row.getAttribute('aria-expanded');
    const go = (r) => { if (r) { e.preventDefault(); r.focus(); } };
    if (e.key === 'ArrowDown') go(rows[i + 1]);
    else if (e.key === 'ArrowUp') go(rows[i - 1]);
    else if (e.key === 'Home') go(rows[0]);
    else if (e.key === 'End') go(rows[rows.length - 1]);
    else if (e.key === 'ArrowRight' && expanded === 'true') go(rows[i + 1]);                      // into the first child
    else if (e.key === 'ArrowLeft' && expanded !== 'true' && level > 1) {                          // up to the parent
      go(rows.slice(0, i).reverse().find((r) => Number(r.getAttribute('aria-level')) === level - 1));
    } else if (e.key === ' ' || (e.key === 'ArrowRight' && expanded === 'false') || (e.key === 'ArrowLeft' && expanded === 'true')) {
      e.preventDefault();
      state.refocus = row.dataset.key;
      row.click();
    } else if (e.key === 'ContextMenu' || (e.key === 'F10' && e.shiftKey)) {                      // row actions menu
      const more = $$('.acts .btn', row).pop();
      if (more) { e.preventDefault(); more.click(); }
    }
  });
  document.addEventListener('keydown', (e) => {
    const tab = e.target.closest && e.target.closest('[role="tab"], [role="radio"]');
    if (!tab || !['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'].includes(e.key)) return;
    const list = tab.closest('[role="tablist"], [role="radiogroup"]');
    if (!list) return;
    const tabs = $$('[role="tab"], [role="radio"]', list).filter((t) => t.closest('[role="tablist"], [role="radiogroup"]') === list && !t.hidden);
    const i = tabs.indexOf(tab);
    const fwd = e.key === 'ArrowRight' || e.key === 'ArrowDown';
    const next = e.key === 'Home' ? tabs[0] : e.key === 'End' ? tabs[tabs.length - 1] : tabs[(i + (fwd ? 1 : -1) + tabs.length) % tabs.length];
    if (!next) return;
    e.preventDefault();
    const listId = list.id;
    next.click();
    // some lists re-render on switch (the open-request strip): focus the newly selected tab in the fresh DOM
    const live = next.isConnected ? next : (listId && $(`#${listId} [aria-selected="true"], #${listId} [aria-checked="true"]`));
    if (live) live.focus();
  });
  const rovingTabs = () => $$('[role="tablist"], [role="radiogroup"]').forEach((list) => {
    const tabs = $$('[role="tab"], [role="radio"]', list).filter((t) => t.closest('[role="tablist"], [role="radiogroup"]') === list);
    const on = tabs.find((t) => t.getAttribute('aria-selected') === 'true' || t.getAttribute('aria-checked') === 'true') || tabs[0];
    tabs.forEach((t) => { t.tabIndex = t === on ? 0 : -1; });
  });
  new MutationObserver(rovingTabs).observe(document.body, { subtree: true, attributes: true, attributeFilter: ['aria-selected', 'aria-checked'], childList: true });
  rovingTabs();
  document.addEventListener('keydown', (e) => {
    if (!(e.metaKey || e.ctrlKey) || e.key.toLowerCase() !== 'f' || e.altKey || anyDialogOpen()) return;
    if (e.target.closest && e.target.closest('.CodeMirror') && !e.target.closest('#respBody')) return; // request editors keep their own find
    if ($('#respTools').hidden || $('#respTools').classList.contains('no-body')) return;
    e.preventDefault();
    if ($('.resp-col .tab.on')?.dataset.tab !== 'rbody') $('#tab-rbody').click();
    openFind();
  });
  $('#tabstrip').addEventListener('contextmenu', (e) => {
    const tab = e.target.closest('.rtab');
    if (!tab) return;
    e.preventDefault();
    const i = [...$$('#tabstrip .rtab')].indexOf(tab);
    showMenu(tab, [
      { label: 'Duplicate tab', onClick: () => { const t = state.tabs[i]; openTab(newTab({ ed: { ...JSON.parse(JSON.stringify(t.ed)), name: `${t.ed.name} copy` }, dirty: true })); } },
      ...(state.tabs[i].cid ? [{ label: 'Reveal in sidebar', onClick: () => { const t = state.tabs[i]; state.view = 'collections'; state.open.add(t.cid); openCategory(folderOf(state.colList, t.cid)); renderSidebar(); requestAnimationFrame(() => { const row = $(`#sideBody [data-key="r:${t.cid}:${t.itemId}"]`) || $$('#sideBody .row.on')[0]; if (row) { row.scrollIntoView({ block: 'nearest' }); row.focus(); } }); } }] : []),
      '-',
      { label: 'Close tab', onClick: () => closeTab(i) },
      { label: 'Close other tabs', onClick: async () => { const keep = state.tabs[i]; for (let j = state.tabs.length - 1; j >= 0; j--) if (state.tabs[j] !== keep) await closeTab(j); } },
      { label: 'Close all tabs', onClick: async () => { for (let j = state.tabs.length - 1; j >= 0; j--) await closeTab(j); } },
    ]);
  });
  $('#tabstrip').addEventListener('keydown', (e) => { // Shift+F10 / the menu key open the same menu
    const tab = e.target.closest('.rtab');
    if (!tab || !(e.key === 'ContextMenu' || (e.shiftKey && e.key === 'F10'))) return;
    e.preventDefault();
    const r = tab.getBoundingClientRect();
    tab.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: r.left + 8, clientY: r.bottom }));
  });
  $('#sideBody').addEventListener('contextmenu', (e) => {
    const btn = e.target.closest('.row')?.querySelector('.acts button[aria-label="More actions"]');
    if (!btn) return;
    e.preventDefault();
    btn.click(); // same menu as the row's More actions button
    showMenu.anchor = e.target.closest('.row'); // Escape returns focus to the row, not the hidden button
  });
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || $('#findBar').hidden || anyDialogOpen() || !$('#popover').hidden || e.defaultPrevented) return;
    if (!e.target.closest || !e.target.closest('.resp-col')) return;
    e.preventDefault(); closeFind();
  });
  document.addEventListener('keydown', (e) => {
    const dlg = $('#dlg');
    if (e.key !== 'Escape' || !dlg.open || !dlg.classList.contains('docked') || !$('#popover').hidden) return;
    if (topDialog().el !== dlg) return; // a popup is open over the drawer: Escape is for the popup
    if (e.target.closest && e.target.closest('.CodeMirror')) return;
    e.preventDefault(); closeDialog();
  });
  // Phones: Escape closes the open sidebar drawer.
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || anyDialogOpen() || !$('#popover').hidden || !$('.app').classList.contains('side-open')) return;
    setSide(false); $('#btnSide').focus();
  });
  { const strip = $('#tabstrip'), upd = () => {
      strip.classList.toggle('fade-left', strip.scrollLeft > 1);
      const sr = strip.getBoundingClientRect(), pinned = [...strip.querySelectorAll('.newtab')].reduce((w, b) => w + b.offsetWidth, 0);
      strip.querySelectorAll('.rtab').forEach((t) => { const r = t.getBoundingClientRect(); t.classList.toggle('clipped', r.left < sr.left - 1 || r.right > sr.right - pinned + 1); });
    };
    new MutationObserver(upd).observe(strip, { childList: true });
    strip.addEventListener('scroll', upd, { passive: true }); new ResizeObserver(upd).observe(strip); }
  // The active request tab stays in view when the strip or the text size changes.
  new ResizeObserver(() => { const on = $('#tabstrip .rtab.on'); if (on) on.scrollIntoView({ block: 'nearest', inline: 'nearest' }); }).observe($('#tabstrip'));
  // Maximised pane: Escape restores both panes.
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || anyDialogOpen() || !$('.split').dataset.max) return;
    if (e.target.closest && e.target.closest('.CodeMirror')) return; // Esc there leaves the editor first
    const btn = $(`.pane-max[data-max="${$('.split').dataset.max}"]`);
    if (btn) btn.click();
  });
  // Menus: Up/Down between items, Escape closes and returns focus.
  $('#popover').addEventListener('keydown', (e) => {
    const items = $$('#popover .mi');
    const i = items.indexOf(document.activeElement);
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const next = items[(i + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length];
      if (next) next.focus();
    } else if (e.key === 'Escape') { e.preventDefault(); hideMenu(true); }
  });
  initDialog();
  let local = false;
  if (isLocalHost(location.hostname)) { // only the local server has an API; don't probe e.g. github.io
    try { local = !!(await api('GET', '/api/info')).dataDir; } catch { /* static copy served locally: website mode */ }
  }

  const badge = $('#modeBadge');
  if (local) {
    setBackend(makeBackend('local'));
    badge.replaceChildren(ui.dot({ tone: 'ok' }), ' Local server');
    badge.className = 'meta';
    badge.title = 'Requests go out from this computer, through your VPN, with no CORS limits.';
    const info = await api('GET', '/api/info');
    state.dataDir = info.dataDir;
    $('#railAutomation').hidden = false; $('#railMocks').hidden = false; $('#railDocs').hidden = false; // local mode: Automation runs Robot Framework projects on this computer
    $('#workspaceName').textContent = info.dataDir.split(/[\\/]/).filter(Boolean).pop() || info.dataDir;
    $('#btnWorkspace').title = `Data folder: ${info.dataDir}`;
    // the folder's name; the whole path in the tooltip (and in Settings > Data)
    $('#dataDir').replaceChildren(h('span', { class: 'dd-path', title: `Data folder: ${info.dataDir}` }, h('bdi', null, info.dataDir.split(/[\\/]/).filter(Boolean).pop() || info.dataDir)));
  } else {
    setBackend(makeBackend('browser'));
    badge.replaceChildren(ui.dot({ tone: 'muted' }), ' Browser');
    badge.className = 'meta';
    badge.title = 'Requests are sent by this browser, so the API must allow CORS. Run ApiMan locally to call any API.';
    state.settings.insecure = false;
    const shared = /\.github\.io$/.test(location.hostname)
      ? ` Note: every site on ${location.hostname} can read this browser storage, so keep real secrets in local mode (python3 server.py) or a folder.` : '';
    $('#dataDir').textContent = window.showDirectoryPicker
      ? `Saved in this browser.${shared}`
      : `Saved in this browser. To keep your data in a folder on this computer, open ApiMan in Chrome or Edge, or run it locally (python3 server.py).${shared}`;
    if (window.showDirectoryPicker) {
      const btn = $('#btnFolder');
      btn.hidden = false;
      btn.onclick = () => pickFolder().catch((e) => e.name !== 'AbortError' && toast(e.message, 'err'));
      let dir = await idbHandle('get').catch(() => null);
      renderAll(); // the app is drawn (empty) behind the question below, not a blank page
      let browserOnly = false;
      try { browserOnly = sessionStorage.getItem('apiman:browserOnly') === '1'; } catch { /* ask */ }
      if (dir && (await dir.queryPermission({ mode: 'readwrite' }).catch(() => 'denied')) !== 'granted') {
        const remembered = dir;
        btn.textContent = `Reconnect folder "${remembered.name}"`;
        btn.onclick = async () => { if ((await remembered.requestPermission({ mode: 'readwrite' })) === 'granted') await useFolder(remembered); };
        dir = browserOnly ? null : await askDataFolder(remembered);
      } else if (!dir && !browserOnly) {
        dir = await askDataFolder(null);
      }
      if (dir) await useFolder(dir, { starting: true });
    }
  }
  if (!backend.dir) await workspace.load(); // local mode: the server's data folder; browser storage: nothing to read
  window.addEventListener('pagehide', () => workspace.flush({ unloading: true })); // after writeTabs (bindChrome)
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') workspace.flush({ unloading: true }); });
  try {
    await Promise.all([refreshCollections(), refreshEnvironments()]);
    await restoreTabs();
  } catch (e) {
    toast(`Couldn't load your data: ${e.message}`, 'err');
  }
  renderEnvPicker();
  renderAll();
  initGitUi(); // Changes and Monitors (git-ui.js)
  sectionHooks.automation = (el) => mountAutomation(el).catch((e) => toast(e.message, 'err')); // the rail's Automation
  sectionHooks.mocks = (el) => renderMocks(el).catch((e) => toast(e.message, 'err'));     // Mock servers
  sectionHooks.docs = (el) => renderDocs(el).catch((e) => toast(e.message, 'err'));       // Docs
  initHosting(); // GitHub and GitLab (hosting-ui.js)
  initUpdates(); // the desktop app's updates (update-ui.js)
  initApprovals(); // an AI app's destructive action waiting for a yes (ai-ui.js)
  initTooltips();
  refreshMocks(); // mock servers already running (mock-ui.js): the collection menu shows them
  if (local) {
    const info = await api('GET', '/api/info').catch(() => ({}));
    if (info.run) headlessRun(info.run); // started by `python3 server.py run`
    watchDataFolder();
    // Automation's own page: opened from "Open in new window", a bookmark or a reload; typing #automation opens it too
    // Automation is a section of this window now: an old #automation address opens it there
    const openAuto = () => { if (location.hash === '#automation') { history.replaceState(null, '', location.pathname + location.search); setSection('automation'); } };
    window.addEventListener('hashchange', openAuto);
    openAuto();
  }
}
