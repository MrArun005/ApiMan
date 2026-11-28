/*
 * ApiMan: a local, private Postman-style API client.
 *
 * Two modes, same UI:
 *  - Local   (python3 server.py): requests go through the local server, so there are no CORS limits and any
 *            VPN host works; collections/environments are JSON files in the server's data folder.
 *  - Browser (e.g. GitHub Pages): requests are sent by the browser (the API must allow CORS); data lives in
 *            this browser, or in a folder you pick (Chrome/Edge).
 *
 * Collections are Postman v2.1 JSON, environments are Postman environment JSON, so files move freely
 * between ApiMan and Postman.
 */
import { $ } from './dom.js';
import { automationWin } from './state.js';
import { hideMenu } from './menus.js';
import { updateDock } from './dialog.js';
import { start } from './start.js';

document.addEventListener('mousedown', (e) => { if (!$('#popover').hidden && !e.target.closest('#popover')) hideMenu(); });
if (automationWin.only) window.name = 'apiman-automation'; // Run → Automation brings this window forward, however it was opened
window.addEventListener('resize', () => requestAnimationFrame(updateDock));

start();
