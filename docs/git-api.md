# Git API (`/api/git/...`)

The server side of "git inside the app": the data folder kept in a git repository, used without a terminal.
Implementation: `backend/gitrepo.py` (operations) and `Handler.git_route` in `backend/http_handler.py` (routes).
Tests: `test_git.py`, run by `python3 test_server.py`.

## Conventions

- Every route needs the session token header (`X-ApiMan-Token`), like all of `/api`. Without it: `403`.
- **Paths are relative to the data folder**, with `/` separators (`payments/Orders.json`), on every OS. When the
  data folder is a subfolder of a bigger repository, `prefix` (in `GET /api/git` and `/status`) is the data folder's
  path inside the repository (`"data/"`), `""` when the data folder is the repository's top. Files outside the data
  folder are never listed or touched by path-taking routes.
- A path is refused (`400`) when it is empty, absolute, has `.`/`..`/empty segments, contains NUL, CR or LF, goes
  through a symlinked folder, or is in a `.git` or `.apiman` folder (any case). On Windows also `\`, `:` and the 8.3
  aliases `GIT~1`/`APIMAN~1`. A leading `-` is allowed: paths are only ever passed after `--` with literal pathspecs,
  so `-x.json`, `*.json`, `[ab].json` and `--upload-pack=x.json` are file names, never options or patterns.
- File names with a newline appear in `/status` (parsing is NUL-separated) but can't be committed or otherwise
  acted on through the API (`400`).
- Errors: `{"error": "message for people", "code": "stable_code", ...extra}`. Input validation errors are `400` with
  `error` only (no `code`); unknown branch/commit/file: `404 {"error": "Not found"}`. Codes are listed per route
  and in [Error codes](#error-codes).
- One operation that changes something runs at a time, server-wide. A second one gets `409 {"code": "busy", "op":
  "<what is running>"}`. Reads (`GET`) never wait and never block: they don't take git's index lock either.
- `fetch`, `pull` and `push` reach the network, so they start a background **job** and answer `202 {"job": {...}}`;
  poll `GET /api/git/job` (every 250–500 ms is plenty) until `running` is false. Same pattern as Robot runs.
- After `pull`, `switch`, `restore`, `discard`, `resolve` and `merge/abort`, files in the data folder change on disk;
  the page's existing `/api/changes` polling sees it (`data_signature` skips `.git`, so commits and fetches alone
  don't trigger a reload).

### Which operations are repository-wide

| Scope | Routes |
|---|---|
| Only the chosen files in the data folder | `commit` (commits exactly `paths`, even if other files are staged), `discard`, `restore`, `resolve`, `file`, `show`, `log` |
| The data folder's files | `status` |
| The whole repository (by nature) | `switch`, `branches` (create/delete), `fetch`, `pull` (merges into the whole work tree), `push`, `merge/continue`, `merge/abort`, `init` |

When `prefix` isn't empty the UI should say that branch, pull and merge operations affect the whole repository at
`root`, not only the data folder.

## Shapes used below

**Side** (one version of a file):

```json
{"text": "file content as UTF-8 (invalid bytes replaced)", "binary": false, "size": 1234, "tooLarge": false}
```

`binary: true` (a NUL in the first 8000 bytes, git's own test) gives `text: null`. Larger than 1 MB (`MAX_TEXT`):
`{"text": null, "binary": null, "size": N, "tooLarge": true}`. A side that doesn't exist (new file has no HEAD
version, deleted file has no working version) is `null`. A symlink's version is its target path, as git stores it.

Line endings are returned exactly as stored. With `core.autocrlf=true` (common on Windows) HEAD has LF and the
working file CRLF: compare ignoring `\r` before deciding a file changed line-by-line.

**Branch info** (in `GET /api/git`, `/status`, `/branches`): `branch` (name, also for a branch with no commits
yet; `null` when detached), `detached` (bool), `head` (full hash or `null` before the first commit), `upstream`
(`"origin/main"` or `null`), `ahead`/`behind` (ints relative to the last fetch; `null` without an upstream).

## Routes

### `GET /api/git` — detect

Never fails for a missing git or a non-repository; this is what the page calls first.

```json
{"installed": true, "version": "2.54.0", "repo": true, "busy": null, "job": null,
 "root": "/Users/me/ApiMan", "prefix": "", "dataIgnored": false, "state": null,
 "identity": {"name": "Ann", "email": "ann@example.com"},
 "remotes": [{"name": "origin", "urls": ["https://•••@github.com/me/api.git"], "pushUrls": ["https://•••@github.com/me/api.git"]}],
 "branch": "main", "detached": false, "head": "3f2c…", "upstream": "origin/main", "ahead": 0, "behind": 2}
```

- Git missing: `{"installed": false, "help": "how to install git on macOS/Windows/Linux"}`.
- Git older than 2.31: `{"installed": true, "tooOld": true, "version": "2.20.0", "help": "..."}`.
- Not a repository: `{"installed": true, "version": ..., "repo": false, "busy": ..., "job": ...}` → offer `init`.
- A repository git or ApiMan refuses: `repo: false` plus `error` and `code` (`unsafe_repo`, `outside_worktree`).
- `dataIgnored: true`: the data folder is inside a repository that ignores it (e.g. ApiMan's own `collections/`
  when run from source). Status shows nothing there; offer `init` to make the data folder its own repository.
- `state`: `null`, `"merge"`, `"rebase"`, `"cherry-pick"` or `"revert"` (the latter three only if started in a
  terminal; ApiMan refuses commit/switch/pull while any is in progress and says so).
- `identity` values are `null` when unset (then show the identity form before the first commit).
- Remote URLs have credentials masked (`user:token@` → `•••@`, secret query values hidden).

### `POST /api/git/init` — make the data folder a repository

Body `{}`. Runs `git init` (branch `main` unless you set `init.defaultBranch`) and adds to `.gitignore` (created or
appended, existing lines kept): `.apiman/`, `*.secret.*`, `.venv*/`, `venv/`, `__pycache__/`, `node_modules/`,
`.DS_Store`. Answer: the `GET /api/git` answer. Nothing is committed.

Errors: `already_repo` (409; the data folder is already in a repository that doesn't ignore it), `unsafe_repo`,
`outside_worktree`, `not_installed`/`too_old` (503).

### `GET /api/git/status`

```json
{"branch": "main", "detached": false, "head": "…", "upstream": "origin/main", "ahead": 1, "behind": 0,
 "state": null, "prefix": "", "truncated": false,
 "files": [
   {"path": "Orders.json", "xy": ".M", "kind": "modified", "staged": false},
   {"path": "New.json", "xy": "??", "kind": "untracked", "staged": false},
   {"path": "b.json", "from": "a.json", "xy": "R.", "kind": "renamed", "staged": true},
   {"path": "c.json", "xy": "UU", "kind": "conflicted", "staged": true, "conflict": {"base": true, "ours": true, "theirs": true}}
 ]}
```

- `kind`: `modified`, `added`, `deleted`, `renamed`, `typechange`, `untracked`, `conflicted`. `xy` is git's
  two-letter porcelain v2 code (index, work tree) for anything finer.
- `conflict` tells which sides exist (`ours: false` = we deleted it, `theirs: false` = they deleted it).
- A rename shows as `renamed` (with `from`) only once staged. A rename made in the folder (not yet committed) shows
  as `deleted` + `untracked`: let the user select both, and commit both paths together.
- Untracked files are listed one by one (`--untracked-files=all`); ignored files are not listed; `.apiman/` is
  never listed, even without an ignore file. A nested repository (e.g. an unpacked project with its own `.git`)
  appears as `"proj/"` and can't be committed. Submodules are not inspected.
- At most 5000 files (`truncated: true` beyond).

### `GET /api/git/file?path=P[&from=OLD]` — both sides of a changed file

```json
{"path": "c.json", "head": Side, "work": Side,
 "conflict": {"base": Side, "ours": Side, "theirs": Side}}
```

`from`: the name in HEAD for a renamed file (`status`'s `from`). `conflict` is present only while the file is
unmerged (`:1:`, `:2:`, `:3:` stages; a missing side is `null`). Use it to build the per-request three-way merge,
then send the final content to `resolve`.

### `POST /api/git/commit` — stage the chosen files and commit only them

Body `{"paths": ["Orders.json", "a.json", "b.json"], "message": "Update orders"}` (1–5000 paths; message non-empty,
≤ 64 KB). New, changed, deleted and renamed files all work (for a staged rename, its old name is added
automatically). Hooks run (`pre-commit`, `commit-msg`…); `--no-verify` is never used. Author: your git config.

Answer `{"commit": "<hash>", "subject": "Update orders"}`.

Errors: `identity` (409, `missing: ["user.name", "user.email"]`: show the form, then `POST /api/git/identity`),
`nothing_to_commit`, `commit_failed` (409, `output`: the hook's/git's output to show as is), `in_progress` (a merge
is going: use `merge/continue`), `busy`, `400` for a folder path or an invalid path.

### `POST /api/git/identity` — set name and email for this repository

Body `{"name": "Ann", "email": "ann@example.com"}` → `git config --local user.name/user.email`. Answer echoes them.
`400` for empty, multi-line, `<`/`>`, a leading `-`, or an email without `@`/with spaces.

### `GET /api/git/branches`

Branch info plus:

```json
{"local": [{"name": "main", "commit": "…", "current": true, "upstream": "origin/main", "gone": false,
            "ahead": 0, "behind": 2, "date": "2026-11-29T10:00:00+01:00", "subject": "last commit"}],
 "remote": [{"name": "origin/main", "remote": "origin", "branch": "main", "commit": "…", "date": "…", "subject": "…"}]}
```

`gone: true`: its upstream was deleted on the remote.

### `POST /api/git/branches` — create

Body `{"name": "feature/x", "from": "main" (optional: branch or commit), "switch": true (optional)}`. Names follow
git's rules (`git check-ref-format --branch`); no leading `-`, no `@{`. Answer: the branches answer.
Errors: `exists`, `404` (unknown `from`), with `switch`: `would_overwrite`.

### `DELETE /api/git/branches/<name>` — delete a merged local branch

URL-encode the name (`feature%2Fx`). Only `git branch -d` (merged branches). Answer: the branches answer.
Errors: `not_merged`, `current`, `404`.

### `POST /api/git/switch`

Body `{"branch": "feature/x"}` for a local branch, or `{"branch": "origin/feature/x"}` for a remote one (creates the
local `feature/x` tracking it). Never forced, nothing discarded. Answer: the branches answer.
Errors: `would_overwrite` (409, `files`: local changes switching would overwrite; nothing changed: offer commit or
discard), `in_progress`, `404`.

### `POST /api/git/fetch` — job

Body `{"remote": "origin"}` (optional: default is the current branch's remote, else `origin`, else the only one).
`202 {"job": {...}}`. Job `result`: `{"remote": "origin", "branch", "upstream", "ahead", "behind"}`.

### `POST /api/git/pull` — job

Body `{}`. Fetch the current branch's remote, then merge its upstream: fast-forward when possible, otherwise a merge
commit; never a rebase. Job `result`:

```json
{"upToDate": false, "fastForward": true, "conflicts": [], "branch": "main", "upstream": "origin/main", "ahead": 0, "behind": 0}
```

With conflicts the job still succeeds (`ok: true`) and `conflicts` lists the paths; `GET /api/git/status` shows
`state: "merge"`. Then: `file` (three sides) → `resolve` each → `merge/continue`, or `merge/abort`.
When the data folder is inside a bigger repository, `conflictsOutside` lists conflicted files outside it (paths from
the repository's top): the page can't settle those, and `merge/continue` answers `conflicts_outside` until they are.

Errors before the job starts: `detached`, `no_upstream` (push first), `upstream_gone` (the remote branch was deleted:
push, or `sync`, puts it back), `in_progress`, `bad_remote`, `unsafe_config`.
Job errors: `would_overwrite` (`files`; nothing changed), `merge_failed` (`output`), and the network ones below.

### `POST /api/git/push` — job

Body `{"remote": "origin"}` (optional, as for fetch). Pushes the current branch to its upstream; the first push
sets the upstream (`origin/<branch>`). Never `--force`. Job `result`: `{"remote", "branch", "upstream", "ahead",
"behind"}`. Errors before start: `detached`, `bad_remote`, `unsafe_config`, `no_remote`. Job errors: `rejected`
(the remote has commits you don't: pull first), `remote_rejected` (a server-side hook or protection refused it;
`detail`), and the network ones.

Network job errors (fetch/pull/push): `auth` (502; sign-in needed or no access; `detail` has git's message with
credentials masked: explain that ApiMan uses the same credentials as git in a terminal, i.e. your OS credential
helper/keychain or SSH key, and how to set them up once), `network` (502, unreachable), `timeout` (504, stopped
after 180 s), `git` (502, other).

### `GET /api/git/job`

`{"job": null}` before any, else the last one:

```json
{"job": {"id": 3, "op": "pull", "running": false, "startedAt": 1732870000.1, "finishedAt": 1732870002.4,
         "ok": true, "result": {...}}}
{"job": {"id": 4, "op": "push", "running": false, ..., "ok": false, "error": "…", "code": "rejected"}}
```

### `POST /api/git/resolve` — settle one conflicted file

Body: exactly one of

- `{"path": "c.json", "content": "final text"}`: write it (UTF-8) and mark resolved (the UI's per-request merge);
- `{"path": "c.json", "take": "ours" | "theirs"}`: that side whole (if that side deleted the file, it is deleted);
- `{"path": "c.json", "delete": true}`: resolve by deleting the file.

Answer: the status answer. Errors: `not_conflicted`, `400` (none or several of content/take/delete).

### `POST /api/git/merge/continue` — conclude the merge

Body `{}`. Commits the merge with git's prepared message (hooks run). Answer `{"commit", "subject"}`.
Errors: `no_merge`, `conflicts_left` (`files`), `identity`, `commit_failed` (`output`).

### `POST /api/git/merge/abort`

Body `{}`. `git merge --abort`: back to exactly the state before the pull. Answer: the status answer.
Error: `no_merge`.

### `GET /api/git/log?path=P[&limit=200]` — a file's history

Follows renames. `limit` 1–1000 (default 200).

```json
{"path": "b.json", "commits": [
  {"commit": "<hash>", "author": "Ann", "email": "ann@example.com", "date": "2026-11-29T10:00:00+01:00",
   "subject": "Rename", "path": "b.json"},
  {"commit": "<hash>", ..., "path": "a.json"}]}
```

`path` per commit is the file's name in that commit (data-folder relative; `null` if it lived outside the data
folder then). A file never committed: `commits: []`.

### `GET /api/git/show?commit=H&path=P` — a file at a commit

`commit`: 4–64 lowercase hex characters. `path`: the name in that commit (from `log`). Answer
`{"commit", "path", ...Side}`. `404` if the file isn't in that commit.

### `POST /api/git/restore` — put an old version back

Body `{"commit": "<hash>", "path": "b.json", "from": "a.json" (optional: its name in that commit)}`. Writes that
version into the working folder as a normal change (review, then commit or discard); history is never rewritten.
Answer `{"path", "commit"}`. `404` if it isn't in that commit. When the file has uncommitted changes it answers
`would_overwrite` (409) unless the body has `"confirm": true`: those changes would be replaced and can't be got back.
`in_progress` (409) during a merge, rebase, cherry-pick or revert.

### `POST /api/git/discard` — throw away changes

Body `{"paths": [...], "confirm": true}` (`confirm` must be exactly `true`, else `400`). Tracked files go back to
HEAD (index and working copy; a staged rename restores the old name too; a staged new file is removed). Untracked
files are deleted, but only the ones named. Paths without changes are ignored. Answer `{"discarded": [...]}`.
Errors: `conflicted` (abort the merge instead), `in_progress` (409: never during a merge or the like, where it
would leave the incoming change out of the merge commit), `400` for a folder.

### `POST /api/git/sync`, `POST /api/git/clone`, `/api/git/remotes` (add, change, remove)

Fetch + merge + push in one job (with an unattended fast-forward-only form for auto-pull), cloning a repository
into a new folder (and switching the data folder to it), and managing remotes: documented with GitHub/GitLab in
[hosting-api.md](hosting-api.md), since that's where the UI uses them. Same conventions and protections as here.

## Error codes

| code | HTTP | meaning / what the UI should offer |
|---|---|---|
| `not_installed` | 503 | git missing (`help` in `GET /api/git`) |
| `too_old` | 503 | git older than 2.31 (`version`) |
| `not_repo` | 409 | data folder isn't in a repository: offer `init` |
| `already_repo` | 409 | `init` on a repository |
| `unsafe_repo` | 409 | git's `safe.directory` refusal (repository owned by another user; `detail`) |
| `outside_worktree` | 409 | the repository's config moves its work tree elsewhere; ApiMan won't use it |
| `busy` | 409 | another operation is running (`op`) |
| `in_progress` | 409 | a merge/rebase/… is in progress (`state`) |
| `identity` | 409 | name/email missing (`missing`) |
| `nothing_to_commit` | 409 | |
| `commit_failed` | 409 | a hook or git refused (`output`) |
| `would_overwrite` | 409 | local changes in the way (`files`); nothing changed |
| `exists`, `not_merged`, `current` | 409 | branch create/delete |
| `detached`, `no_upstream`, `no_remote` | 409 | pull/push preconditions (`remotes` for `no_remote`) |
| `bad_remote` | 409 | remote URL isn't https/ssh (`remote`) |
| `unsafe_config` | 409 | the repository's own config has settings ApiMan won't run with (`keys` for network ones) |
| `rejected` | 409 | push not fast-forward: pull first |
| `remote_rejected` | 502 | server refused the push (`detail`) |
| `merge_failed` | 409 | merge failed for another reason (`output`) |
| `run_going` | 409 | clone with switch, or auto-sync, while a run is going |
| `not_conflicted`, `no_merge`, `conflicts_left`, `conflicted` | 409 | conflict workflow |
| `auth` | 502 | sign-in needed / no access (`detail`) |
| `network` | 502 | remote unreachable (`detail`) |
| `timeout` | 504 | stopped after the time limit (30 s reads, 120 s local writes, 180 s network) |
| `too_large` | 413 | git's answer passed 16 MB |
| `git` | 409/502 | anything else (`output` sometimes) |
| `os` | 500 | a file system error (permissions…) |

## Security model

Threat: the data folder's repository is **untrusted content**. A shared folder, an unpacked zip (ApiMan's Robot
project import can unpack a `.git` folder), or a repository someone handed you can carry a hostile `.git/config`,
hooks and `.gitattributes`. The page itself is trusted (session token, localhost, Origin/Host checks: unchanged),
but values it sends may come from imported content, so they're validated as if hostile.

### Process and environment

- `git` is run with argument lists (`subprocess`, never a shell), `stdin` closed, in a new session on macOS/Linux
  (no controlling terminal, so nothing can prompt there; the whole process group is killed on timeout) and with no
  console window on Windows.
- Environment: every inherited `GIT_*` variable is dropped (`GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`,
  `GIT_OBJECT_DIRECTORY`, `GIT_CONFIG_PARAMETERS`/`GIT_CONFIG_COUNT`, `GIT_TRACE*`, `GIT_ALLOW_PROTOCOL`,
  author/committer variables…) except your own choices: `GIT_CONFIG_GLOBAL`, `GIT_CONFIG_SYSTEM`,
  `GIT_CONFIG_NOSYSTEM`, `GIT_SSH`, `GIT_SSH_COMMAND`, `GIT_SSH_VARIANT`, `GIT_SSL_CAINFO`, `GIT_SSL_CAPATH`,
  `GIT_EXEC_PATH`, `GIT_HTTP_USER_AGENT`, `GIT_CEILING_DIRECTORIES`.
- Set: `LC_ALL=C` (parseable messages), `GIT_TERMINAL_PROMPT=0`, `GIT_ASKPASS=` and `SSH_ASKPASS=` (empty),
  `SSH_ASKPASS_REQUIRE=never`, `GIT_PAGER=cat`, `GIT_EDITOR=:`, `GIT_SEQUENCE_EDITOR=:`, `GIT_MERGE_AUTOEDIT=no`,
  `GIT_LITERAL_PATHSPECS=1` (no glob or `:(magic)` in paths), `GIT_ALLOW_PROTOCOL=https:ssh` (overrides every
  `protocol.*.allow` config, also for submodules: `ext::`, `file://`, `git://`, `http://` and remote helpers are
  refused by git itself), and for read-only commands `GIT_OPTIONAL_LOCKS=0` (status never writes the index).
- Network commands get `GIT_SSH_COMMAND`: yours (environment, else your global `core.sshCommand`), else
  `ssh -oBatchMode=yes`; this also outranks a `core.sshCommand` in the repository's config.
- Every command has a timeout and a 16 MB cap on each output stream; past either, git (and what it started) is
  killed and the answer is `timeout`/`too_large`. File sides sent to the page are capped at 1 MB, status at 5000
  files, history at 1000 commits.

### Configuration overrides

`git config --list --show-scope` is read first (it executes nothing). Then every command gets `-c`:

- Always: `core.fsmonitor=false`, `core.askPass=`, `diff.external=`, `log.showSignature=false`,
  `core.protectNTFS=true`, `core.protectHFS=true`, `submodule.recurse=false`, `fetch.recurseSubmodules=false`,
  `user.useConfigOnly=true` (no guessed author), plus `--no-pager`.
- If the repository's **own** config (scope `local` or `worktree`, including files it `include`s) sets any key that
  runs a program, that key is re-set to your own (global/system) value, or emptied when you have none:
  `core.fsmonitor`, `core.askPass`, `core.sshCommand`, `core.gitProxy`, `core.alternateRefsCommand`, `core.pager`,
  `core.editor`, `sequence.editor`, `diff.external`, `diff.<driver>.command`, `diff.<driver>.textconv`,
  `gpg.program`, `gpg.<format>.program`, `remote.<name>.uploadpack`, `remote.<name>.receivepack`,
  `log.showSignature`.
- The repository's own `credential.*` settings are dropped (`credential.helper=` resets the helper list) and your
  own credential settings re-applied: only your keychain/credential manager ever sees a credential request.
- **Read-only commands** (detect, status, file, log, show, branches) additionally: `core.hooksPath=<an empty
  private folder>` (no hook runs, yours included), and the repository's own `filter.<driver>.clean/smudge/process/
  required` and `merge.<driver>.driver` are overridden the same way. Content is read with `git cat-file blob`
  (never runs filters or textconv); `log` runs with `--no-textconv --no-ext-diff --no-show-signature`; `status`
  with `--ignore-submodules=all` (git would otherwise run inside submodules, whose config we haven't read).
- A repository key that `-c` can't express (a `=` or newline inside its name) is refused (`unsafe_config`) rather
  than guessed.
- **Network commands** refuse to run (`unsafe_config`, `keys`) while the repository's own config sets anything that
  could hand your credentials to someone else: `http[s].[<url>.]sslVerify/sslCAInfo/sslCAPath/sslBackend/sslCert/
  sslKey/proxy/proxySSL*/curloptResolve/cookieFile/saveCookies`, `remote.<name>.proxy`. (An `-c` override can't
  reliably beat a URL-specific `http.<url>.*` key, so refusing is the safe answer.)
- Remote URLs are checked before any network command (after `insteadOf` rewriting, via `git remote get-url`, fetch
  and push URLs): only `https://…`, `ssh://…` and scp-style `user@host:path` (host of 2+ characters, no `://`, no
  `::`, no leading `-`). This is in addition to `GIT_ALLOW_PROTOCOL`.

Why not `GIT_CONFIG_NOSYSTEM`: it removes *your* system config (on Windows that's where Git Credential Manager and
`autocrlf` live) and leaves the repository's config, the attacker-controlled scope, untouched.

### Repository discovery

- git's `safe.directory` check is kept (CVE-2022-24765 family: a repository owned by another user, e.g. a planted
  `C:\.git` or `/tmp/.git` above the data folder, is refused: `unsafe_repo`). ApiMan never adds `safe.directory`.
- The work tree must be the repository's own: `top/.git` must be that git dir (or a `gitdir:` file pointing to it,
  for linked worktrees and submodules). A `core.worktree` pointing at, say, your home folder (which contains the
  data folder) is refused (`outside_worktree`), so a pull or switch can't write outside the data folder's
  repository. The data folder must be inside the work tree.

### Request validation

- Paths: see Conventions. Resolved inside the data folder with no symlinked folder on the way (the same rule as
  `Store._safe_dir`); `.git`/`.apiman` refused; passed only after `--` with literal pathspecs, or as `rev:path`
  (which starts with a hash, `HEAD` or `:n:`). ApiMan's own writes (`resolve` content, `restore` from another name)
  are atomic, never through a symlink, never over something they didn't create.
- Branch names: a strict character set, no leading `-`, no `@{`, and `git check-ref-format --branch` must return
  the name unchanged. Starting points are resolved with `rev-parse --verify --end-of-options`. Remote names:
  `[A-Za-z0-9_][A-Za-z0-9._-]*` and must exist. Commits: 4–64 hex characters.
- Push refspecs are built as `refs/heads/<branch>:refs/heads/<upstream>` (never a leading `+`); `--force` is never
  used anywhere; nor `--no-verify`, `--recurse-submodules`, `git clean`, `reset --hard` or `checkout --force`.
- Errors and remote URLs returned to the page have URL credentials masked (`scheme://•••@host`).

### Tested (`test_git.py`)

Hostile inputs (`--upload-pack=…` as a branch, remote, starting point and path; `../`, absolute, `.git/`, `.GIT/`,
`.apiman/` paths; a symlinked folder leading outside); an `ext::` remote (refused by ApiMan, and by git through
`GIT_ALLOW_PROTOCOL` when called directly) and a `file://` remote; a repository whose config sets `core.fsmonitor`,
`core.pager`, `pager.log`, `diff.external`, a required filter driver selected by `.gitattributes`, a textconv
driver, `gpg.program` + `log.showSignature`, `core.hooksPath`, with every hook a sentinel-touching script: no
read-only route creates the sentinel (and plain git does, as a control); credential helper, `core.askPass` and
`core.sshCommand` from the repository config never run during a fetch against a server that demands credentials,
which ends quickly with `auth`; credentials in a remote URL never appear in answers; `http.sslVerify=false` and a
URL-specific proxy are refused; a fetch against a server that never answers is stopped (`timeout`); inherited
`GIT_DIR`/`GIT_WORK_TREE`/`GIT_INDEX_FILE` are ignored; a `core.worktree` pointing outside is refused; the busy
lock; routes without the session token.

### Residual risk (what remains for a repository you chose to open)

- **Writing operations run the repository's hooks and its own filters/merge drivers**, exactly like git in a
  terminal: `commit` and `merge/continue` (pre-commit, commit-msg, post-commit…), `switch` (post-checkout), `pull`
  (post-merge, reference-transaction), `push` (pre-push); `fetch` and creating or deleting a branch run none, and `add`/checkout during commit/discard/restore/resolve
  (clean/smudge filters). For a repository you don't trust, those are arbitrary programs. Reading (the git panel's
  status, diffs and history) is safe; acting on such a repository is as safe as running git on it yourself. A
  future "trust this repository" step could gate writing operations.
- Your own global/system configuration is trusted completely (your credential helper, LFS filters, global hooks,
  `sshCommand`).
- Content checked out by `pull`/`switch` is git's to sanitise (`core.protectNTFS/HFS` are forced on). Symlinks in
  the repository are checked out as symlinks; ApiMan's discovery doesn't follow them and request paths can't go
  through one, and `/file` shows a link's target text, not what it points to.
- A hostile repository can point its remote at any https/ssh host; your credential helper then answers for that
  host only (normal git behaviour). Keep git itself up to date: bugs in git's own parsing are outside this layer.
- On Windows, Git Credential Manager (your system helper) may open its own sign-in window; the job waits for it up
  to the 180 s network limit.
- The lock is server-wide and covers changing operations only; reads run concurrently (safe because they take no
  locks), and a terminal git running at the same time is only protected by git's own `index.lock`.

### Not verified here

Developed and tested on macOS (git 2.54). The tests are written for Windows too (CI runs `python test_server.py` on
`windows-latest`): no shell, binary file writes, `core.autocrlf=false` in the test config, Windows-invalid names
skipped, symlink tests skipped without the privilege, `taskkill` for timeouts. Unverified on Windows until CI runs:
that an empty `GIT_ASKPASS` is passed through (the `-c core.askPass=` override covers it either way), hooks run via
Git for Windows' `sh`, and drive-letter/8.3-name path comparisons.
