# In-app updates: wiring `updater.py` into the desktop app

`updater.py` (standard library only) does the whole update: check GitHub, download, verify, unpack, stage next to the
installed app, and swap it in on restart through a small helper script. `server.py` only has to expose it, and the
page only has to show it. This page has the calls, the routes, the state, the UI flow, and what the update does and
doesn't protect against.

## 1. The calls

```python
import updater

# once, at import time (cheap: reads version.txt, works out where the app is installed; no network)
UPDATER = updater.Updater() if FROZEN else None
```

In `main()`, **after** the "desktop app opened twice" block (so a second launch, which only shows the running copy,
never runs it) and before binding the server:

```python
    if FROZEN:
        updater.on_startup()   # tells a waiting update helper "the new version started"; removes leftovers
        UPDATER.maybe_check()  # background check if one is due (at most every 6 hours); returns at once
```

`on_startup()` must run early and on every desktop start. The helper treats "no word from the new version within
120 s" as a failed start and rolls back. If the call is missing, every update rolls back.

| Call | Blocks? | Does |
|---|---|---|
| `UPDATER.state()` | no | the state dict (below) |
| `UPDATER.maybe_check()` | no | starts a background check if one is due; returns the state |
| `UPDATER.check(force=True)` | yes, ≤ 8 s | asks GitHub now (still respects a rate-limit back-off); returns the state |
| `UPDATER.download()` | no | `available`/`error` → `downloading` → `installing` → `restart` (or `error`); raises `updater.Busy` otherwise |
| `UPDATER.cancel()` | no | stops a download; back to `available` |
| `UPDATER.install()` | no | only needed after `download(install=False)`: `ready` → `installing` → `restart` |
| `UPDATER.restart()` | no | writes and starts the helper; **the caller must then quit the app** (see below); raises `Busy` unless `restart` |

`updater.Busy` means the operation doesn't fit the current status: answer **409** with its message.
`updater.UpdateError` from `restart()` means the helper couldn't be started; the state already says why (`error`).

`Updater()` keyword arguments after `platform` (`api_url`, `api_hosts`, `download_hosts`, `insecure_http`,
`launch_wait`, `quit_wait`) are for tests only. Production code passes none of them, and none can be set from the
environment.

## 2. Routes (behind the existing session token check, like every `/api` route)

| Route | Handler | Answer |
|---|---|---|
| `GET /api/update` | `UPDATER.maybe_check()` | 200 state (`{"enabled": false, ...}` when `UPDATER` is `None`: a source checkout) |
| `POST /api/update/check` *(optional, for a "Check for updates" menu item)* | `UPDATER.check(force=True)` | 200 state |
| `POST /api/update/download` | `UPDATER.download()` | 200 state · 409 `Busy` |
| `POST /api/update/cancel` *(optional)* | `UPDATER.cancel()` | 200 state |
| `POST /api/update/install` | `UPDATER.install()` | 200 state · 409 `Busy` |
| `POST /api/update/restart` | `UPDATER.restart()`, then quit | 200 `{"ok": true}` · 409 `Busy` · 500 state on `UpdateError` |

Restart, in `server.py`:

```python
    def update_restart(self):
        UPDATER.restart()                       # raises Busy -> 409
        self.reply(200, {"ok": True})       # server.py's existing JSON reply
        threading.Timer(0.4, quit_app).start()  # let the answer reach the page first

def quit_app():
    try:
        import desktop
        desktop.quit()                          # closes every window: desktop.run() returns, main()'s finally runs
    except Exception:
        pass
    threading.Timer(5, lambda: os._exit(0)).start()  # whatever happens, this process must end: the helper waits for it
```

and in `desktop.py`:

```python
def quit():
    for w in list(webview.windows):
        w.destroy()
```

The helper waits for **this process's PID** (`os.getpid()`, the PyInstaller onedir process that runs the server and
the window) to exit, for up to 120 s. Then it swaps and relaunches. If the app doesn't quit in that time, nothing
changes.

PyInstaller picks `updater` up through `server.py`'s import. If it's only imported lazily, add `"--hidden-import",
"updater"` to `tools/build_desktop.py`.

## 3. State

```json
{
  "enabled": true,
  "current": "1.5.0",
  "latest": "1.6.0",
  "notes": "Release notes (the release body, Markdown, ≤ 20 000 chars, may be empty)",
  "url": "https://github.com/MrArun005/ApiMan/releases/tag/v1.6.0",
  "status": "downloading",
  "progress": 0.42,
  "error": ""
}
```

| `status` | Meaning | Next |
|---|---|---|
| `idle` | no newer release known (or offline, or a check failed: always quiet) | `check` |
| `checking` | asking GitHub | → `available` / `idle` |
| `available` | `latest` is newer than `current` | `download` |
| `downloading` | `progress` 0..1 | `cancel`; → `installing` / `error` / `available` (cancelled) |
| `ready` | downloaded, verified, unpacked (only with `download(install=False)`) | `install` |
| `installing` | copying the verified app next to the installed one | → `restart` / `error` |
| `restart` | staged; waiting for the user to restart | `restart` |
| `error` | `error` says what happened and what to do; when ApiMan can't replace itself it includes `url` for a manual download | `download` (retry), `check` |

`enabled` is false in a source checkout (`current` = `"dev"`), on Linux (no release asset), and when the app isn't
laid out as expected. In that case, hide everything.

## 4. UI flow and copy (all existing components: DESIGN.md)

1. **On load**, and again every few hours while the app is open: `GET /api/update`.
2. **`available`**: one `muted` toast per version per session: *"ApiMan 1.6.0 is available."* Also a header command
   in `.top-actions`: `ui.button({ label: 'Update' })` with a `ui.dot('ok')`. It stays until the update is done, so a
   missed toast isn't the only way in.
3. **Click Update**: a Dialog titled *"Update ApiMan"*. Body: *"Version 1.6.0 is available. You have 1.5.0."*, then
   the release notes as `.pre-line` text (or *"No release notes."*), then a `ui.hint`: *"Your collections and settings
   aren't touched."* Footer: **Download** (primary), *Not now*.
4. **Download**: `POST /api/update/download`. The dialog body becomes `ui.progress()` driven by `progress` (poll
   `GET /api/update` every 500 ms while `downloading`/`installing`), with the line *"Downloading 1.6.0…"*, then
   *"Installing…"*. Footer: *Cancel* (→ `POST /api/update/cancel`). Closing the dialog keeps the download going; the
   header button shows the progress state.
5. **`restart`**: the dialog (or, if closed, a `warn` toast *"ApiMan 1.6.0 is ready. Restart to finish."* plus the
   header button now labelled *Restart to update*) shows *"ApiMan 1.6.0 is installed. Restart to start using it. Your
   tabs and unsaved work are kept as on any restart."* Footer: **Restart now** (primary), *Later*. If a run is going,
   say so and disable Restart: the same rule as switching folders.
6. **Restart now**: `POST /api/update/restart`, then show *"Restarting…"*. The window closes by itself and the new
   version opens within a few seconds.
7. **`error`**: an `err` Note in the dialog with `error` verbatim (it already says what to do), plus *Open download
   page* (opens `url` in the browser) and *Try again* (→ download). Background checks never show errors.

*Later* keeps the staged update until ApiMan quits. On the next start, `on_startup()` removes it and the update is
offered again (one more download). That's deliberate: an update is applied only on an explicit restart.

## 5. What happens on disk

| Where | What |
|---|---|
| `~/Library/Application Support/ApiMan/updates/` (macOS), `%LOCALAPPDATA%\ApiMan\updates\` (Windows) | the updater's own folder, 0700: `check.json` (ETag, cached release, back-off), `staging/` (downloads and unpacks, each in a fresh 0700 temp folder), `apply-update.sh`/`.ps1` (the helper, deletes itself), `pending` (a helper is at work), `started` (the new version's "I'm up"), `update.log` (the helper's log: read it when an update "didn't happen") |
| next to the app: `.ApiMan.app.update` / `.ApiMan.update` | the verified new version, staged on the same disk, so the swap is a rename |
| next to the app: `.ApiMan.app.old` | the previous version, kept until the new one reports in, then deleted |
| next to the app: `.ApiMan.app.failed` | a new version that didn't start, during a rollback (deleted right after) |

It's separate from the data folder on purpose: you can switch or share the data folder, but the updater's folder
stays put.

**The helper** (`/bin/sh` on macOS; Windows PowerShell 5, hidden, `-NoProfile -ExecutionPolicy Bypass`, no console
window) does this:

1. Waits for the app's PID to exit (≤ 120 s; otherwise it changes nothing).
2. Renames app → `.old`, then `.update` → app. If either rename fails, it puts the old one back and relaunches it.
   On Windows each rename is retried for about 10 s, in case a virus scanner holds a file.
3. Launches the app (macOS `open`, falling back to the executable; Windows `ShellExecute` on the exe).
4. Waits ≤ 120 s for `started` to contain the new version (written by `on_startup()`).
   - Yes: deletes `.old`.
   - No: rolls back (new → `.failed`, `.old` → app) and relaunches the old version.
5. Removes `pending` and itself.

Every path in the helper is written into a fixed header: `shlex.quote` for sh, and for PowerShell a base64 literal
decoded at run time, so no quote, `$`, backtick or smart quote in a path can end the string. The body is a constant.
On Windows, only .NET calls on exact paths are used (no wildcard-expanding cmdlets). The script is UTF-8 with a BOM,
so non-ASCII user names survive Windows PowerShell 5.

**When ApiMan can't replace itself** (macOS App Translocation, a disk image, a folder the user can't write such as
Program Files or `/Applications` for a non-admin): `download()` goes straight to `error` before downloading anything,
with *"…Download ApiMan 1.6.0 yourself from <release page> and replace the app."* A folder that turns out unwritable
at install time gives the same message.

## 6. What the verification protects against, and what it doesn't

This is the order of checks:

1. The release list comes from `api.github.com` over TLS with certificate checks.
2. Drafts, pre-releases and pre-release tags are ignored. Only a strictly newer semver is offered.
3. The asset must be `ApiMan-macOS.zip` or `ApiMan-Windows.zip`, ≤ 300 MB, with a `sha256:` `digest`. GitHub's API
   reports one for every asset; it was present for both v1.4.1 assets. A release without a digest is never offered.
4. The download URL and every redirect hop must be HTTPS to `github.com`, `objects.githubusercontent.com` or
   `release-assets.githubusercontent.com`. v1.4.1 really goes github.com → release-assets.githubusercontent.com.
   Its size must match, and its SHA-256 must equal the digest. Otherwise it's refused.
5. Unpacking refuses the following: `..`, absolute paths, drive letters and backslashes; duplicate names, compared
   case-insensitively; more than 20 000 entries; more than 1 GB actually written; links outside the bundle (checked
   lexically, then on disk after every link exists, so chains can't escape); and anything written through a link.
   It keeps executable bits and links, and drops setuid and group/world write.
6. The unpacked app must contain the same executable as the running app, and its bundled `version.txt` must equal the
   release version, before anything next to the installed app is touched.

**It protects against:** network attackers (TLS plus the host allowlist), a corrupted or truncated download (the
digest), a hostile or broken zip, and being downgraded or sent a pre-release.

**It does not protect against:** anyone who can publish a release on the repository (a stolen maintainer token or a
compromised workflow), or GitHub itself. The digest comes from the same GitHub API as the file, and the build is
unsigned and not notarised, so there's no signature independent of GitHub. If that matters later, the upgrade path is
an Ed25519 signature over the zip with a public key baked into the app. Stdlib has no Ed25519, so that means a
vendored verifier or signing with platform code signing and checking `codesign`/Authenticode before the swap.

**Privacy:** the check is an unauthenticated `GET` with `User-Agent: ApiMan-updater` and, after the first check,
`If-None-Match`. It sends no version, user, machine or data-folder details. GitHub sees the IP address, as with any
download.

## 7. Releases

- `tools/build_desktop.py` bundles `version.txt` from `APIMAN_VERSION`, which the workflow sets to the tag on tag
  builds and to `dev` otherwise. The workflow's *Version stamp* step fails the build if the file is missing or
  different. The file lands in `Contents/Resources/version.txt` (macOS, linked from `Contents/Frameworks/`, which is
  `sys._MEIPASS`) and `_internal/version.txt` (Windows). This was checked with a local PyInstaller 6.22 build.
- **v1.4.1 and earlier have no updater and no `version.txt`.** Users install the first release that has the updater
  by hand, once. From then on, updates are in-app.
- The repository is named once, in `updater.REPO`. After the rename, change that constant. GitHub's redirects for
  renamed repositories also work for the API, but only to `api.github.com`.

## 8. Checks

- `python3 test_updater.py`: 33 unit and end-to-end tests. The end-to-end runs the real helper on macOS.
  `APIMAN_LIVE_UPDATE=1` adds a read-only check against the real GitHub.
- `python tools/ci_updater.py`: the same end-to-end (update and rollback) on whichever OS runs it. It's in the
  workflow's macOS + Windows build matrix.
