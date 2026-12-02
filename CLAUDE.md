# ApiMan: working rules for Claude sessions

ApiMan is a local, private Postman-style API client: `index.html` + native ES modules in `js/` (entry `js/main.js`) + `app.css` (no build step, no bundler, no dependencies), served by `server.py`, a thin entry point for the `backend/` package (Python standard library only; module map and import direction in `backend/__init__.py`, keep imports one-way and each piece of mutable state in one owner module, used as `module.NAME`). Read `README.md` for features and the Safety section before changing anything security-related.

## UI: the design system is the only way to build UI

Read **`DESIGN.md`** before any UI change. Every piece of UI is one of its components, built from its tokens:

- Build controls with the `ui.*` functions in `js/ui.js` (`ui.button`, `ui.input`, `ui.select`, `ui.field`, `ui.check`, `ui.seg`, `ui.toolbar`, `ui.emptyPane`, …). Never create a `button`, `input`, `select` or `textarea` directly in feature code.
- Use only classes listed in `tools/design-system.json`. If a need isn't covered, change the system first (DESIGN.md, the registry, the component's CSS section and its `ui.*` function), then use it. Never style something on the spot.
- CSS: one section per component in `app.css`, in DESIGN.md order; values come from the `:root` tokens; no raw colours outside token definitions; regions only place components (position, size, order, spacing), never restyle them.
- A primary button is the one action that completes a surface, and at most one is in view per surface: Send, a dialog's confirming button, the welcome screen's first action, and the ones DESIGN.md names (Commit, Start, Save page, the current step of a setup). `ui-lint` lists them by name; `layout-check` counts them. Toasts carry a tone (`toast(msg, 'ok' | 'warn' | 'err' | 'muted')`).

## Code: ES modules in `js/`

- One module per concern, explicit `import { … } from './x.js'` / `export`; no globals, no `window.*` hand-offs. A binding another module must change gets a setter in its owning module (`setBackend`, `holdDynamicValues`), never a shared mutable bag.
- Load-time code (listeners on `document`/`window`, the `start()` call) lives in `js/main.js`. Feature modules call each other freely inside functions, but nothing may read another module's binding while modules are still evaluating.
- Logic that doesn't need the DOM goes in a pure module (header says `Pure:`; it imports only pure modules) and gets unit tests in `tests/js/`.

## Checks: run all before calling any change done

```bash
node tools/ui-lint.mjs                       # must print: everything is built from the design system
node tools/module-check.mjs                  # must end: imports resolve, no load-time reads across a cycle
node --test tests/js/                        # unit tests for the pure modules
python3 server.py --port 5599 --no-browser --data "$(mktemp -d)" &
APP=http://127.0.0.1:5599/ node tools/layout-check.mjs   # must end with: PASS: no layout failures
APP=http://127.0.0.1:5599/ node tools/consistency-check.mjs   # must end with: PASS: every component has one set of values
python3 test_server.py                       # server self-check
```

`ui-lint` checks every class, raw control and colour against the system. `layout-check` drives the real app through 724 combinations of width, sidebar, layout, text size, density, divider and panel, and fails on clipped controls, overlaps, notes or toasts spilling out of their area, and small targets. `consistency-check` measures every component on every screen (height, padding, radius, font size, weight, line height) and fails when one component has two sets of values; a deliberate variant is declared there as its own named component. A failing check is a bug to fix, not to skip or loosen.

## Safety

Scripts in imported collections are untrusted: they run in a sandboxed worker with no network of their own. Anything that lets a script reach the network or change where a request goes must keep the guarantees described in README.md → Safety (destination checks against saved variables, asking the user, refusing in the Runner). Don't weaken them to make a feature work.

## Git

Collections in `collections/` hold tokens and are git-ignored; never commit them.
