# ApiMan design system

Every piece of UI is one of the components below, built from the tokens below. There is nothing else.

- **New need?** Use a component and its existing variants. If none fits, change the system first (this file, `tools/design-system.json`, the component's CSS section and its `ui.*` function), and then use it. Never style something on the spot.
- **Enforced.** `node tools/ui-lint.mjs` fails on any class that isn't in `tools/design-system.json`, any button / input / select / textarea created outside a component function, and any raw colour outside the tokens. `node tools/layout-check.mjs` checks every component at every size.
- **One stylesheet section per component**, in the order of this file. A region may place components (position, size, margin, order, flex), never restyle them (colour, border, type).

## 1. Tokens (`:root` in `app.css`)

| Group | Tokens |
|---|---|
| Space (8-point grid) | `--s1` 4 (the half step: only inside small things) · `--s2` 8 · `--s3` 16 · `--s4` 24 · `--s5` 32 · edges `--gutter` 24, `--side-gutter` 16 |
| Type (four sizes, no others) | `--fs-small` 12 (labels, meta, hints, badges) · `--fs-body` 14 (what you read or type) · `--fs-title` 18 (a page's, dialog's or card's title, the request name) · `--fs-display` 28 (at most one per screen) · code `--fs-code` (the user's setting) · faces `--font-ui`, `--font-code` |
| Size (multiples of 8) | controls `--h` 32 · compact `--h-sm` 24 · tab rows `--h-bar` 40 · request bar `--h-req` 48 · list rows `--row-h` 32 · icons `--icon`, `--icon-sm` · dots `--dot` |
| Radius | `--r` controls · `--r-lg` containers · `--r-xl` dialogs · `--r-pill` |
| Colour | surfaces `--bg` (the ground: header, sidebar) `--panel` (work area, cards, dialogs) `--hover --sunken` · filled controls `--fill --fill-2` · lines `--line --line-strong --line-control` (faint tints of the accent, never grey) · text `--ink --ink-2 --muted` · `--focus` (accent) · `--select` · tones `--ok --warn --err --redirect` · methods `--get --post --put --patch --delete --other` · code `--j-key --j-str --j-num --j-lit` · segmented `--seg-track --seg-on --seg-on-edge` · overlays `--scrim`, `--shadow`, `--shadow-sm` · light `--ambient` (the accent's glow on the ground), `--rim` (the lit top edge of the work area) |
| User knobs | `--text-scale`, `--code-size`, `--d` (density), `--code-lh` (Settings → Appearance) |

**Hierarchy, in this order:** size (the four steps above), then weight (`--w` 400 text, `--w-med` 500 labels and actions, `--w-bold` 600 titles), then colour (`--ink` → `--ink-2` → `--muted`). One primary action per surface. A screen has at most one display-size line.

**Ambient light:** the ground (header, sidebar, status bar) shows `--ambient`, a faint glow of the accent from the top corner; the work area sits on it and catches it at its top edge (`--rim`). Regions over the ground are transparent so the light reads as one surface.

Light and dark themes redefine the colour tokens only. Neutrals carry a little indigo; areas are told apart by surface tone and tinted shadows (`--shadow-sm` is a soft ring), not by outlines. Buttons, inputs and pickers are filled (`--fill`), never outlined. The default accent is indigo `#4f46e5` (`#818cf8` in dark).

## 2. Shared vocabulary

Every component uses the same words for the same thing:

| Kind | Classes | Meaning |
|---|---|---|
| Size | `.small` | the compact size (`--h-sm`) of Button, Input, Select, StatusCode |
| Tone | `.ok` `.warn` `.err` `.muted` `.live` | success, attention, failure, quiet, going on now (the accent: a run in progress): Pill, Count, Note, Meta values, Log lines, Progress, Dot, Plot, inline marks |
| State | `.on` | selected / current / active: Segmented option, Tab, Tree row, Menu item, Document tab, Swatch, Dot |
| | `.off` | present but switched off (struck-out table row, hidden-but-reserved dot) |
| | `.open` | expanded (tree caret) |
| | `.busy` `.done` `.show` `.stale` `.clipped` `.menu-open` `.dragging` | in progress · just succeeded · visible (toast) · outdated content · cut by its container · its menu is open · being dragged |
| Hidden | `[hidden]`, `.ovf` | not shown · folded into a More menu |

## 3. Components

Each row: the root class, its variants (modifiers), its parts, and the function that builds it (`ui.*` in `js/ui.js`; `kvTable` and `codeEditor` in `js/editor.js`). Static markup in `index.html` uses the same classes.

| # | Component | Root & variants | Parts | Build with |
|---|---|---|---|---|
| 1 | **Button** | `.btn` · `.primary` `.ghost` `.danger` `.solid` · `.small` · `.icon` · a toggle: `.ghost` with `aria-pressed` (`pressed: true` shows it on, e.g. tag chips) | `.lbl`, `svg` | `ui.button()`, `ui.iconButton()` |
| 2 | **Input** | `input`, `select`, `textarea` · `.small` · `.bare` (no box: inside bars, tables, pickers) · `.code` (the code font at the code size: paths, addresses, tokens) · `.num` (numbers) · `.title` (the request name) · textarea `.prose` `.short` | select chevron | `ui.input()`, `ui.select()`, `ui.textarea()` |
| 3 | **Field** | `.field` · `.narrow` `.grow` · layouts `.grid-2` (`.lead`: the first column twice as wide, e.g. the live browser beside its steps) `.grid-3` `.field-row` | `label`, control, `.hint` | `ui.field()` |
| | Field types | `.chip` (a compact labelled control in a pill: `.chip-label`, a `.bare` select or input, a trailing icon Button; a run's options) · `.secret-field` (input + icon button) · `.slider-row` (range + number + `.unit`) · `.swatches` (colour) · `.search-field` (search icon, a `.bare` input, its `kbd`: the sidebar filter) | `.swatch` `.custom` | `ui.secretField()`, static markup |
| 4 | **Check** | `label.check` · `.align-end` | `input[type=checkbox]`, `span`, `small` | `ui.check()` |
| 5 | **Segmented** | `.seg` · `.block` | options `.seg-btn` (radio) or `.tab` (tab), `.count`/`.dot` inside, More button `.seg-more` | `ui.seg()`, `fitTabs()` |
| 6 | **Badge** | `.pill` · tone · `.count` · tone · `.status-code` · `.s2` `.s3` `.s4` `.s5` `.err` · `.small` · `.mtag` · `.GET` `.POST` `.PUT` `.PATCH` `.DELETE` `.HEAD` `.OPTIONS` | | `ui.pill()`, `ui.count()`, `ui.status()`, `ui.method()` |
| 7 | **Dot** | `.dot` · `.ok` (live, answering, passed) · `.warn` (unsaved, running) · `.err` (failed, not answering) · `.muted` · `.off` · `.dots` (a strip of results, oldest to newest) | | `ui.dot()`, `ui.dots()` |
| 8 | **Text** | `.label` · `.hint` (`.one-line`; `.path`: a long path on one line, cut at its start, the whole path in `title`) · `.note` (tone) · `code.inline` · `pre.code-block` · `kbd` · `mark` · `.pre-line` | | `ui.hint()`, `ui.note()`, `ui.kbd()` |
| 9 | **Toolbar** | `.pane-tools` · `.boxed` (find bar) · **ActionRow** `.actions` | `.tool-group` (right-aligned actions), `.spacer` | `ui.toolbar()`, `ui.actions()` |
| 10 | **SectionHead** | `.section-head` | `.label`, `.hint`, a trailing control | `ui.sectionHead()` |
| 11 | **Meta** | `.meta` | items; values in `b` (tone `.ok` `.warn` `.err` `.muted`); hide hooks `.m-reason` `.m-time` `.m-size`; `.sending`, `.elapsed` | `ui.meta()` |
| 12 | **TreeRow** | `.row` · `.collection` · state `.on` `.menu-open` | `.caret` (`.open`), `.folder-ico`, `.name`, `.sub`, `.time`, `.acts` | `rowActs()`, tree renderers, `categoryNodes()` (data-folder categories: caret, `.folder-ico`, name, `.sub` count) |
| 13 | **ResultRow** | `.test-row` · `.compact` | Pill, name, `.msg` | `ui.result()` |
| 14 | **Log** | `.console` · `.scroll` (a live log: fixed height, scrolls) | `.line` (tone), `.src` | `ui.logLine()` |
| 15 | **Table** | `table.kv` (editable key/value) · `table.grid` (read-only) · `.boxed` | `.chk` `.type` `.act` `.file-pick` `.fname` · `.num` `.tight` `.v` `.r` `.mono` · `.clip` (a long URL or path: one line, cut, the whole text in `title`; never spills past the table) · `.wide` (a column shown only from 900 px up: detail a narrow window can do without) · rows `.off` `.ghost` `.on` (selected) | `kvTable()`, `ui.table()` |
| 16 | **CodeView** | `.code-editor` · `.short` `.fill` `.readonly` `.codegen` · `pre.out` · `.line-diff` · `.preview` (`.tall`: most of the window, for Robot's report and log; `.themed`: a page with its own light and dark ground, the collection docs) · `.docs-preview` | `.editor-host`, CodeMirror (`CodeMirror*`, `cm-*`), JSON marks `.j-key` `.j-str` `.j-num` `.j-lit`, diff `.n` `.sign`, rows `.del` `.ins` `.gap` | `codeEditor()`, `renderLineDiff()` |
| 17 | **EmptyState** | `.empty-state` (compact, in lists) · `.fill` (owns a pane: centred icon, title, one line) · `.drop` (drop zone) | `svg`, `strong` title, `p`, shortcuts `dl.keys`, `pre.code-block`, ActionRow | `ui.empty()`, `ui.emptyPane()` |
| 18 | **Dialog** | `dialog` · `.over` (a popup opened from inside a dialog: it sits on top, and closing it returns to the dialog below as it was) `.confirm` `.wide` `.full` (all but a margin of the window: Automation over the API client) · `.full.page` (the whole window: Automation's own, a raised panel on the ground, its heading a PageHead) `.drawer` `.docked`; a footer with nothing visible is hidden | `.dlg-shell` `.dlg-head` `.dlg-body` (`.tall`) `.dlg-foot` (`.push-left`) `.dlg-tabs` `.dlg-after`; a click on the dim area around it closes it like Cancel, unless something was typed in it | `openDialog()` (`background: true` for a prompt nobody asked for just now: it waits until every dialog is closed), `ask()`, `closeOnClickAway()`, `topDialog()`, `anyDialogOpen()` |
| 19 | **Menu** | `.popover` | `.mi` (`.on`, `.danger`), `.sep`, `.mi-tab` `.mi-name` `.mi-sub`, `.peek`; anchor `.ctx-anchor` | `showMenu()` |
| 20 | **Toast** | `.toast` · tone (`ok` done, `warn` needs you, `err` failed, `muted` information) · `.show` | tone icon, text | `toast(message, tone)`: a light surface like menus, bottom-right over the work area; problems stay 6 s, the rest 2.6 s |
| 21 | **Progress** | `.bar` · tone · `.split` (shares side by side, each a `div` in its tone: passed, failed, running) | fill `div` | `ui.progress()`, `ui.splitBar()` |
| 22 | **DocumentTabs** | `.tabstrip` | `.rtab` (`.on`, `.clipped`, `.preview`: a request opened to look at, in italics, which the next one opened takes the place of until it is edited, sent or double-clicked), `.tname`, Dot, close = Button `.btn.icon.small.x`, `.newtab`, `.alltabs` | `renderTabs()` |
| 23 | **RequestBar** | `.reqbar` (`data-method`) | method Select, `.url-wrap` (`#url`, `.url-hl`, `.v`), `.send` (`.busy`), `.resolved` | static markup |
| 24 | **Chart** | `.chart` (bars, oldest to newest, on faint gridlines) · `.small` (a run trend inside a Card) · **Ring** `.ring` (a share as a circle: pass rate) · `.large` | one `div` per bar, height = value, tone (`ok` `warn` `err` `muted`) as a soft gradient, `.on` marks the latest, the value in `title`; Ring: `svg` with `.track` and `.arc` (tone), the share in `b` | `ui.chart()`, `ui.ring()` |
| 25 | **Card** | `.card` in a `.cards` grid (as many columns as fit) · tone (`ok` `warn` `err`: a stripe on top, the last result) | `.card-head` (title, Badge, a trailing Ring or Dot), then Text, Meta, Chart `.small` with a Meta caption, an ActionRow; raised a little, more on hover · `.action`: the whole card is one button, an icon in `.card-ico`, a title, a hint (the welcome screen) | `ui.card()`, `ui.actionCard()` |
| 26 | **Stat** | `.stats` (a row of tiles, as many as fit) of `.stat` | `.stat-body` with `.stat-label` (sentence case), `.stat-value` (a big number, tone) and `.stat-sub` (one line of context); an optional Ring before it | `ui.stat()`, `ui.stats()` |
| 27 | **Plot** | `svg.plot` (drawn in the tone's colour) · `.spark` (a small trend in a table row) · **Donut** `.donut` (shares of a whole) | Plot: `.gridline`, `.axis` labels, `.fill` (a soft gradient under the line), `.line` (smooth), `.pt` per value (tone: failures stand out), the value in `title`; Donut: `svg` with one `.seg` per share (tone), the total in `b`, a `.legend` of `.legend-item` (Dot, name, value) | `ui.area()`, `ui.spark()`, `ui.donut()` |
| 28 | **Panel** | `.panels` (a wide and a narrow column; one on a phone) · `.even` (two equal columns) · `.detail` (a section page: a narrow `.panel-col` of lists to pick from, and the picked one's detail) of `.panel` · `.flush` (a list or table edge to edge: the dashboard's Needs attention, Projects, Recent runs) | `.panel-head` (title, a Badge, one line of context, `.panel-trail` for controls on the right), `.panel-body` (a Plot, a Donut and its legend, a `table.grid`, or `.panel-row`s: a Badge, `.panel-row-text` with a title and a hint, a small Button; `.pick` makes the row a choice and `.on` marks the chosen one, `.tag-end` puts the Badge at the end, a method tag may lead), `.panel-foot` (one muted line that closes the panel) | `ui.panel({ foot })`, `ui.panels()`, `ui.panelsEven()`, `ui.panelsSplit(left, detail)`, `ui.panelRow({ lead, on, onClick, tagEnd, note })` (the row's status is a **State**, `ui.state()`: a dot and a word after the text, never a Badge; only for something live or something that needs the user: `ok` for running, `warn` for a gap or a change, `err` for a failure; a resting state such as Stopped, Saved or a count is `note`, plain muted words. So a list carries a Badge only on its exceptions, and a panel head at most one) |
| 29 | **Rail** | `.rail-btn` · `.on` (the current section, with `aria-current`) | an icon; always labelled | static markup |
| 30 | **SearchTrigger** | `.search-trigger` (the header's search box) | icon, `.search-label`, `kbd` | static markup; opens the Palette |
| 31 | **Palette** | `dialog.palette` (the command palette, Ctrl/Cmd+K) | `.pal-search` (icon, input, `kbd`), `.pal-chips` (ghost small Buttons, pressed = on), `.pal-list` of `.pal-group` and `.pal-item` (`.on`: Method or `.pal-ico`, `.pal-name`, `.pal-sub`), `.pal-foot` | `openPalette()` |
| 32 | **FileRow** | `.chg-row` · `.on` (the file shown on the right) | a checkbox, `.chg-name` (name, then `.chg-path`), `.chg-kind` (M A D R U, in its tone) | `ui.fileRow()` |
| 33 | **PageHead** | `.page-head` (a screen's own heading: the Automation dashboard, a project's run) | `.page-head-text` (an optional back Button, `.page-title-row` with `h1.page-title` and Badges, `.page-sub`), `.page-actions` (its Buttons, right-aligned) | `ui.pageHead()` |
| 34 | **Timeline** | `.timeline` (a run's steps as they happen) | `.tl-group` (a test: its name, its status in a tone or `.now`), `.tl-step` (`.tl-mark` `.ok` `.err` `.warn` `.now` or waiting, `.tl-text` with `.tl-sub` and, for a step the user takes, `.tl-act`: its own small Button; `.tl-time`) | `ui.timeline()`, `ui.tlGroup()`, `ui.tlStep()`; `ui.steps()` (`.timeline.steps`): a setup's steps in order, the current one a ring with a dot and its own primary Button, the ones to come an empty ring with no button, a line joining them |
| 35 | **BrowserFrame** | `.browser` (the page a UI test drives, live) | `.browser-bar` (`.browser-dots`, `.browser-url`: the address or the step, a Badge), `.browser-view` (an `img.preview` or an EmptyState), `.browser-foot` (a caption) | `ui.browserFrame()` |
| 36 | **Setting** | `.set-group` (a titled box of settings: `.set-title`, `.set-rows`) | `.set-row` (`.set-label`: the name and one line about it; `.set-control`: its control, at the right) · `.stack` (the control on a line of its own: a slider). A Check inside `.set-rows` is a row with its box at the right | `ui.settingGroup()`, `ui.settingRow()` |

### Buttons: which one

| Where | Button |
|---|---|
| Toolbar actions, in a `.tool-group` | `ui.button({ label, variant: 'ghost', size: 'small' })` |
| Actions inside content (forms, empty states), in an `.actions` row | `ui.button({ label, size: 'small' })` |
| Header commands | `ui.button({ label })` |
| Icon only (always labelled) | `ui.iconButton(icon, label)`, `size: 'small'` in rows and tables |
| Primary | the one action that completes a surface, and at most one in view per surface (the work area, a section page, a dialog, a drawer): Send; a dialog's confirming button; Commit; Start (a stopped mock server that can answer); Save page (docs not saved, or changed since); the current step of a stepper. Never one per row, never in a toolbar, never Save in the title row. Disabled, it is grey, never a pale accent |
| Destructive | `variant: 'danger'` (dialog footers: `danger` + `solid`) |

Four levels: **primary** (accent, raised), **secondary** (the default: a white, raised face), **ghost** (no face until the pointer is on it; toolbars, the quieter of a pair) and **danger** (ghost in the error colour; solid only in a confirming footer). Fields are the only controls with a 1px edge at rest (`--line-field`, 3:1), so a field is never mistaken for a button. The chosen row of any list is neutral (`--row-on`); the accent is for the primary action, focus, variables and what is live. An icon button's name shows in a Tooltip (`.tip`, js/tooltip.js), not the browser's title bubble.

## 4. Regions (layout only)

Regions place components on the page. They own position, size, order and spacing, never colour, border or type.

`.app` (rail · sidebar · work area, header above, status bar below) · header `.top` (`.brand` `.logo-bg` `.wordmark` `.top-actions` `.top-end` `.env-picker`) · `.rail` (the sections) · `.statusbar` (branch and changes, data folder, server) · `.section-view` (Changes: `.changes` `.chg-side` `.chg-list` `.chg-commit` `.chg-main` `.chg-diff` `.chg-history` `.chg-commit-row` `.chg-subject`; Monitors: `.monitors` `.editing` `.mon-list` `.mon-form` `.mon-secrets`; both replace the sidebar) · `.auto-dash` (the Automation dashboard: one gap between its blocks) · sidebar `.side` (`.side-tabs` `.side-search` `.side-body` `.side-section` `.side-foot` `.data-dir` `.dd-path`, phone `.side-open`) · `.work` (a raised panel on the ground: rounded, a soft ring) · `.welcome` (`.welcome-inner` `.welcome-cols` `.shortcuts`) · `.editor` · `.titlebar` (`.crumb`) · `.split` (`.pane-col` `.req-col` `.resp-col` `.resizer` `.pane-max`) · tab rows `.tabs` · `.pane` · `.resp-body` · `.ws` (`.ws-log` `.ws-compose`) · `.drag-tip` · utilities `.sr-only` `.spacer` `.mono` `.desktop-only` `.fade-left` `.fade-right` `.skip-link`.

## 5. Writing

- Hints explain, once. Labels name. Toasts say what happened and the one next step, in one short sentence, with the tone that matches: an error is never shown as `ok`.
- A hint is never cut to a few letters: it wraps or moves to its own line. Long values (paths, URLs) stay on one line, cut at the start or end, with the whole value in `title`.
- Numbers use tabular figures; timings and sizes come from `fmtMs()` / `fmtSize()`.
