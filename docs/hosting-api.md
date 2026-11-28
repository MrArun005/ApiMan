# GitHub and GitLab API (`/api/hosting/...`, plus clone, remotes and sync in `/api/git/...`)

The server side of "connect GitHub or GitLab": sign in, pick a repository, clone it as the workspace (data folder),
sync, propose changes as a pull/merge request, see open requests and check out a teammate's branch, all without a
terminal. Implementation: `backend/hosting.py` (providers, sign-in, requests) and `backend/gitrepo.py` (clone,
remotes, sync: plain git). Tests: `test_hosting.py`, run by `python3 test_server.py`.

Everything in [docs/git-api.md](git-api.md) applies here too: the session token header on every route (`403`
without it), the error shape `{"error", "code", ...extra}`, `400` with `error` only for invalid input, `404 {"error":
"Not found"}`, one changing git operation at a time (`409 busy`), and **jobs**: routes marked *job* answer `202
{"job": {...}}`; poll `GET /api/git/job` until `running` is false, then read `ok` and `result` (or `error`, `code`).
There is one job slot for all git and hosting operations.

"GitHub" below also means GitHub Enterprise Server, and "GitLab" also self-hosted GitLab, once its address is added
in settings.

## Hosts

A request names a host by its **base URL**: `"https://github.com"`, `"https://gitlab.com"`, or one added in
settings (`"https://git.example.com"`). Any other value is refused (`400`). The API address follows from it:
`https://api.github.com` for github.com, `<base>/api/v3` for GitHub Enterprise, `<base>/api/v4` for GitLab.

### `GET /api/hosting/settings`

```json
{"githubClientId": "", "autoPullMinutes": 0,
 "hosts": [{"provider": "gitlab", "base": "https://git.example.com", "name": "Company GitLab", "clientId": ""}]}
```

`hosts` lists only the added ones (github.com and gitlab.com are always there). `clientId` (GitHub Enterprise only):
the OAuth app for device sign-in on that server.

### `PUT /api/hosting/settings`

Body: any of `githubClientId`, `hosts` (the whole list, replaced), `autoPullMinutes` (0 = off, up to 1440). A host
`base` must be `https://host[:port]` with nothing after it: no path, query, user name or password; it can be an
internal address (that's the point of self-hosting). At most 20 hosts; github.com/gitlab.com can't be re-added.
Answer: the new settings. `400` with a message for anything invalid.

The settings file is `~/.apiman-hosting.json` (owner-only), deliberately **outside the data folder**: an imported
collection, a project zip or a cloned repository can't add a host, and only this authenticated route changes it.

## Signing in

Tokens are kept by **git's credential helper** (macOS Keychain, Git Credential Manager on Windows, libsecret or the
memory cache on Linux), the same place `git push` in a terminal looks. ApiMan never writes a token to its own files
and never sends one back to the page. Signing in replaces the credential git held for that host; signing out
removes it, for git in a terminal too.

If git has **no credential helper**, sign-in routes answer `409 {"code": "no_helper", "fix": "<one command>"}` and
`GET /api/hosting/accounts` says so up front. Show the `fix` line with a copy button: the user runs it once in a
terminal, then tries again. The command is:

| OS | `fix` |
|---|---|
| macOS | `git config --global credential.helper osxkeychain` |
| Windows | `git config --global credential.helper manager` (Git Credential Manager ships with Git for Windows) |
| Linux | `git config --global credential.helper 'cache --timeout=28800'` (memory only, 8 hours; libsecret is better where installed) |

ApiMan never falls back to git's plaintext `store` helper. If the user configured `store` themselves, `helper`
reports `plaintext: true`: warn that tokens are then kept unencrypted in `~/.git-credentials`.

### Flow A: personal access token (works with no setup, every provider)

1. Tell the user which token to create, with a link:
   - GitHub: Settings → Developer settings → Personal access tokens. Classic with the **`repo`** scope, or
     fine-grained for the chosen repositories with **Contents: Read and write**, **Pull requests: Read and write**
     (Metadata: Read is automatic). (Enterprise: the same pages on that server.)
   - GitLab: Preferences → Access tokens, scope **`api`** (`read_repository` + `write_repository` is enough for
     clone/pull/push, but not for listing repositories or opening merge requests).
2. `POST /api/hosting/token` `{"host": "https://github.com", "token": "<pasted>"}`.
3. ApiMan calls the provider's "current user" endpoint with it; if that works, the token is stored with `git
   credential approve` for that host and read back to make sure the helper kept it.

Answer:

```json
{"host": "https://github.com", "provider": "github", "login": "ann", "name": "Ann Example",
 "kind": "classic", "scopes": ["repo", "read:org"], "needed": ["repo"], "missing": [], "ok": true}
```

- `kind`: GitHub `classic`, `oauth` (a `gho_` token) or `fine-grained`; GitLab `personal`.
- `scopes`: what the token has, or `null` when the provider doesn't reveal it: GitHub fine-grained tokens (their
  permissions only show when used; `needed` then lists the permissions to tick) and GitLab tokens on servers older
  than 15.5. `missing: null` means "can't tell".
- `ok: false` (something `missing`): the token is stored anyway (it identifies the user), but show what to add.
  GitLab adds `canPushPull` (true with `api` or with both repository scopes).
- Errors: `400` (empty or has spaces), `no_helper`, `bad_token` (502: the provider refused it; nothing stored),
  `network`, `redirect_refused`, `too_large`, `store_failed` (409: the helper didn't keep it).

### Flow B: GitHub device flow ("Sign in with GitHub", needs a client id)

Needs an OAuth app's client id: `GITHUB_CLIENT_ID` in `backend/hosting.py` (empty in this repository) or the
`githubClientId` setting (`clientId` per GitHub Enterprise host). `GET /api/hosting/accounts` has `deviceFlow:
true` on a host where it's available; otherwise show only Flow A.

1. `POST /api/hosting/device/start` `{"host": "https://github.com"}` →
   `{"id": "…", "userCode": "ABCD-1234", "verificationUri": "https://github.com/login/device", "expiresIn": 900, "interval": 5}`.
   Without a client id: `409 {"code": "no_client_id"}`. For a GitLab host: `400`.
2. Show `userCode` large, with a copy button, and open `verificationUri` in the browser (the user signs in to
   GitHub there and enters the code).
3. Every `interval` seconds, `POST /api/hosting/device/poll` `{"id": "…"}`. Each call is one quick check, never a
   wait. Answers:
   - `{"state": "pending", "retryIn": 5}`: keep polling. After GitHub's `slow_down` the answer also has a new
     `interval`; use it. Polling too early is harmless (answered without asking GitHub).
   - `{"state": "done", ...}`: signed in; the same fields as the token answer.
   - `{"state": "expired" | "denied" | "failed", "error": "…"}`: stop; offer to start again.
   - `404`: unknown or finished `id`.

The device code GitHub uses to hand out the token stays in the server's memory and is never sent to the page.

#### Enabling device flow (owner, once)

GitHub → Settings → Developer settings → OAuth Apps → New OAuth App: any name and homepage, callback URL
`http://127.0.0.1` (unused by device flow), then tick **Enable Device Flow** and save. Copy the **Client ID** (not a
secret; no client secret is needed or used) into `GITHUB_CLIENT_ID`, or let users paste it into the
`githubClientId` setting. Scope requested: `repo`. Organisations that restrict OAuth apps must approve it.

### `GET /api/hosting/accounts`

```json
{"helper": {"configured": true, "name": "osxkeychain", "plaintext": false},
 "accounts": [
   {"host": "https://github.com", "provider": "github", "name": "GitHub", "deviceFlow": false,
    "signedIn": true, "login": "ann", "valid": true},
   {"host": "https://gitlab.com", "provider": "gitlab", "name": "GitLab", "deviceFlow": false,
    "signedIn": false, "login": null, "valid": null}]}
```

The helper is asked with `git credential fill` in a way that can't prompt. When it holds a credential, one cheap
"current user" call confirms it (`valid: false` plus `error`/`code`, e.g. `bad_token`, when it no longer works: a
password or a revoked token). Answers are cached for 60 seconds per host (dropped on sign-in/out and settings
changes). No helper: `helper: {"configured": false, "code": "no_helper", "fix": "…"}` and every account has `code:
"no_helper"`. A credential the user already had for the host (from git in a terminal) shows as signed in.

### `POST /api/hosting/signout`

`{"host": "https://github.com"}` → `git credential reject` of what the helper holds for that host →
`{"host", "signedOut": true, "hadCredential": true}`. (The token stays valid at the provider; revoking it is the
provider's page.)

## Repositories

### `GET /api/hosting/repos?host=H[&page=1][&perPage=30][&q=text]`

The signed-in user's repositories (GitHub: owned, collaborator, organisation member; GitLab: membership), most
recently pushed first.

```json
{"host": "https://github.com", "page": 1, "hasMore": true,
 "repos": [{"name": "apis", "owner": "ann", "fullName": "ann/apis", "private": true, "defaultBranch": "main",
            "cloneUrl": "https://github.com/ann/apis.git", "webUrl": "https://github.com/ann/apis",
            "pushedAt": "2026-11-28T10:00:00Z", "description": "…", "id": 123}]}
```

- `page` 1–1000, `perPage` 1–100. `q` filters by name (GitLab searches server-side; GitHub filters the user's first
  1000 repositories, since its API can't search "repositories I can access").
- Every field is checked; a value that fails is `null`. `cloneUrl` is built from the host and the checked
  `fullName`, never taken from the provider's answer; `null` means the name isn't one ApiMan will clone.
- Errors: `not_signed_in` (409), `no_helper`, `bad_token`, `forbidden`, `rate_limited`, `network`.

### `POST /api/hosting/repos` — create an empty repository

`{"host", "name", "private": true (default), "description": ""}`. Name: letters, digits, `.`, `_`, `-`. Answer: one
repository as above. `409 exists` if the name is taken.

### `POST /api/hosting/publish` — put this folder on the host (*job*)

`{"host", "name", "private", "description"}`: creates the repository, adds it as `origin`, pushes the current
branch with upstream. Before the job: `no_commits` (commit first), `exists` (already has an `origin`), `detached`,
`in_progress`, `not_signed_in`. Job result: `{"repo": {...}, "completed": ["create", "remote", "push"], "branch",
"upstream", "ahead", "behind"}`. On failure the job has `failedStep`, `completed` and `recovery` (see Propose).

## Clone (*job*): `POST /api/git/clone`

```json
{"url": "https://github.com/ann/apis.git", "parent": "/Users/ann/Projects", "name": "apis", "shallow": false, "switch": true}
```

- `url`: `https://` only, no user name/password/token in it (credentials come from the helper). Use a repository's
  `cloneUrl`.
- `parent`: an absolute path to an existing folder. `name` (optional; default: the repository name): letters,
  digits, spaces, `.`, `_`, `-`, not starting with `.`/`-`, not ending in `.git`. `<parent>/<name>` must not exist
  (`409 exists`, with `path`).
- `shallow: true`: only the latest commit (`--depth 1`); fine for working, history is short.
- `switch: true`: when the clone is done it becomes the data folder (as `POST /api/data-folder`). Refused up front
  with `409 run_going` while a run is going; if a run started during the clone, the result has `switched: false`
  and `switchError`. After switching, reload the page's collections.

Job result: `{"path": "/Users/ann/Projects/apis", "branch": "main", "upstream": "origin/main", "shallow": false,
"switched": true}`. Job errors: `auth` (not signed in, or no access: offer sign-in), `network`, `timeout` (15
minutes), `git`. A failed or stopped clone leaves nothing behind. There's no percentage: show the job as running.

## Remotes (data folder's repository)

| Route | Body | Answer |
|---|---|---|
| `POST /api/git/remotes` | `{"name": "origin", "url": "https://github.com/ann/apis.git"}` | `{"remotes": [...]}` |
| `PUT /api/git/remotes/<name>` | `{"url": "git@github.com:ann/apis.git"}` | `{"remotes": [...]}` |
| `DELETE /api/git/remotes/<name>` | | `{"remotes": [...]}` |

`remotes` is the shape of `GET /api/git`'s `remotes`. URLs: `https://…`, `ssh://…` or `user@host:path`, nothing
else (no `http://`, `file://`, `ext::`, local paths, leading `-`, spaces), and **never with credentials**: an https
URL with any `user@` and an ssh URL with `user:password@` are refused (`400`), so nothing secret is ever written to
`.git/config`. Names: `[A-Za-z0-9_][A-Za-z0-9._-]*`. `PUT` leaves the remote with exactly that URL (separate push
URLs are removed). Errors: `exists` (add), `404` (unknown name), `not_repo`, `busy`.

## Propose changes (*job*): `POST /api/hosting/propose`

```json
{"branch": "ann/update-orders", "message": "Update orders", "paths": ["payments/Orders.json"],
 "title": "Update the orders requests", "body": "…markdown, passed through untouched…", "base": "main", "remote": "origin"}
```

Steps, in order: **branch** (create `branch` from the current HEAD and switch to it; your changes come along),
**commit** (exactly `paths`, as `POST /api/git/commit`), **push** (with upstream; never forced), **request** (open
the PR on GitHub or MR on GitLab against `base`, default: the repository's default branch). `base` and `remote` are
optional. The host and project come from the remote's URL (`https://host/owner/repo(.git)`, `ssh://…`,
`git@host:owner/repo.git`), and the host must be github.com, gitlab.com or one in settings (`unknown_host`).

Checked before anything changes (`400` / `409`): branch name (git's rules; `exists` if it's already a local branch),
message, paths, title (one line, ≤ 256), body (≤ 64 KB), `identity`, `in_progress`, `detached`, `unknown_host`,
`not_signed_in`, `unsafe_config`, `busy`.

Job result: `{"branch", "commit", "number": 12, "url": "https://github.com/ann/apis/pull/12", "base": "main",
"completed": ["branch", "commit", "push", "request"]}`.

If a step fails, the job has `ok: false`, the step's own `code`/`error`, and:

| `failedStep` | `completed` | state left | `recovery` says |
|---|---|---|---|
| `branch` | `[]` | nothing changed | |
| `commit` | `["branch"]` | on the new branch, changes uncommitted | fix (e.g. `identity`, a hook's `output`) and commit, or switch back |
| `push` | `["branch", "commit"]` | commit on the local branch only | `POST /api/git/push`, then `POST /api/hosting/pulls` |
| `request` | `["branch", "commit", "push"]` | branch pushed | `POST /api/hosting/pulls` again, or the website |

Nothing is undone automatically, so nothing is lost. Typical `request` failure: `exists` (a request for that branch
is already open) or `provider` with the provider's message.

### `POST /api/hosting/pulls` — open a request for the current branch

`{"title", "body", "base" (optional), "remote" (optional)}`. The branch must already be pushed (`no_upstream`
otherwise). Answer `{"number", "url", "base"}`. Use it to finish a propose whose last step failed.

## Pull/merge requests for the workspace

### `GET /api/hosting/pulls[?remote=origin]`

```json
{"host": "https://github.com", "project": "ann/apis", "remote": "origin",
 "pulls": [{"number": 12, "title": "…", "author": "bob", "branch": "bob/fix", "base": "main", "fork": false,
            "forkRepo": null, "updated": "2026-11-29T10:00:00Z", "url": "https://github.com/ann/apis/pull/12",
            "draft": false, "checks": null}]}
```

Up to 50 open requests, most recently updated first. `branch: null` with `branchInvalid: true` when the provider's
branch name isn't one git accepts safely (such a request can't be checked out). `url` is `null` unless it's on the
host's own website. `checks` is always `null` for now (not available from the list endpoints without one call per
request); `fork: true` means the branch lives in someone else's copy (`forkRepo` on GitHub).

### `POST /api/hosting/pulls/checkout` — switch to a request's branch (*job*)

`{"number": 12, "remote": "origin" (optional)}`. The branch name is read from the provider for that number (never
from the page) and validated (`400` if git would refuse it). Then:

- Same repository: fetch that branch and switch to it, tracking `origin/<branch>`. If you already have a local
  branch of that name, ApiMan switches to it as it is (`existing: true`, `note`, `behind`): pull to update it.
- Fork: fetched by the request's own ref (`refs/pull/N/head` / `refs/merge-requests/N/head`) into a local branch
  `pull/<N>` with no upstream. **Read-only**: the fork isn't added as a remote and pushing won't update the
  request (`readOnly: true` and a `note` to show).

Job result: `{"number", "branch", "fork", "readOnly", "existing", "upstream", "ahead", "behind", "note"?}`. Errors:
`would_overwrite` (409, `files`: local changes in the way; nothing changed: offer commit or discard),
`in_progress`, `detached`, `not_found`, and the network codes.

## Sync (*job*): `POST /api/git/sync`

`{}` (or `{"remote": "origin"}`): fetch; if behind, merge the upstream (fast-forward when possible, else a merge
commit, never a rebase); then push if ahead, or if the branch isn't on the remote yet (sets its upstream). Never
forced.

Job result: `{"merged": null | <pull's result>, "pushed": true, "conflicts": [], "skipped": null, "branch",
"upstream", "ahead", "behind"}`. With conflicts the job is `ok: true`, `conflicts` lists them and nothing was
pushed: hand over to the conflict screens (`file` → `resolve` → `merge/continue`, or `merge/abort`), then sync
again. Errors: as pull and push (`would_overwrite`, `rejected` if the remote moved during the sync, `auth`, …).

### Auto-pull

`autoPullMinutes` is stored in settings; there is **no server-side timer** (a background thread would need to
coordinate with runs, the page's own git actions and a closed laptop). The page drives it: every
`autoPullMinutes`, if the git panel isn't busy, call `POST /api/git/sync` with `{"auto": true}`. That form is safe
to fire unattended: fetch and **fast-forward only**, never a merge commit, never a push, refused with `409
run_going` while a run is going (and skipped as `skipped: "run_going"` if one starts during the fetch), `409 busy`
if another git operation is running (ignore it), and when local changes would be overwritten or the branches have
diverged the job is `ok: true` with `skipped: "would_overwrite"` / `"diverged"` and nothing changed (show a quiet
"sync needed" hint). Without an upstream: `409 no_upstream`.

## Error codes (new here; the git ones are in git-api.md)

| code | HTTP | meaning / what to offer |
|---|---|---|
| `no_helper` | 409 | git has no credential helper; show `fix` |
| `no_client_id` | 409 | device flow not set up: use a token |
| `not_signed_in` | 409 | no credential for the host (`host`): sign in |
| `bad_token` | 502 | the provider refused the stored/pasted token: sign in again |
| `forbidden` | 502 | token lacks a scope/permission (provider's message included) |
| `not_found` | 502 | the provider doesn't know it, or the token can't see it |
| `rate_limited` | 502 | try again later |
| `exists` | 409 | name taken: repository, remote, branch, folder, or the request is already open |
| `provider` | 502 | any other provider answer (status and its message, cleaned) |
| `redirect_refused` | 502 | the provider redirected to another site (or too often): not followed |
| `too_large` | 502 | provider answer over 4 MB |
| `network` | 502 | couldn't reach the host / took over 20 s |
| `store_failed` | 409 | the helper didn't keep the token |
| `unknown_host` | 409 | the remote isn't on a known host (`remote`): add the host in settings |
| `unknown_project` | 409 | can't tell owner/repo from the remote URL |
| `no_commits` | 409 | publish needs a commit |
| `run_going` | 409 | clone+switch or auto-sync while a run is going |
| `diverged` | — | only as auto-sync's `skipped` |

## Security model

### Credentials

- Stored only by the user's git credential helper, through `git credential fill/approve/reject` with the fields on
  **stdin**: never on a command line, in an environment variable, a URL, `.git/config`, ApiMan's files, a log, an
  error, a job or an answer. The git used for this runs in an empty private folder outside any repository, so only
  the user's own (global/system) helpers answer, never a repository's; with `GIT_TERMINAL_PROMPT=0`,
  `credential.interactive=false` and `GCM_INTERACTIVE=never`, so asking can't open a prompt.
- Missing helper: a specific answer and the one-line fix; no plaintext fallback.
- A token is read from the helper inside the request (or job) that needs it and dropped when that ends. Account
  checks are cached without the token. Git commands (clone, push, fetch) authenticate through the same helper, as
  in a terminal: no token is ever passed to git by ApiMan. Hosts with no helper aren't supported rather than worked
  around with a one-shot helper: a token that can't be kept would mean asking for it on every push.
- Provider error text is cleaned before use: the token, and anything after `Bearer`/`token`/`Basic`/
  `Authorization`/`PRIVATE-TOKEN`, is replaced with `•••`; URL credentials are masked; 500 characters at most.

### Outgoing requests (SSRF)

- Only to configured hosts: github.com/api.github.com, gitlab.com, and base URLs the user added through the
  authenticated settings route (stored outside the data folder; nothing imported or cloned can add one). A request
  can't name an arbitrary URL; paths are built by ApiMan from checked values (`owner/repo` segments, numbers).
- `https` only (verified with `config.tls_context()` plus `--ca-file`), no proxy, 20 s timeout per request, 4 MB
  per answer.
- Redirects are followed only within the same scheme, host and port (3 at most); a redirect elsewhere is refused
  before any request (with or without the token) is sent there.
- Links handed to the page (`url`, `webUrl`, `verificationUri`) must be on the host's own website, else `null` (or
  the standard page).

### Untrusted content

- Provider text (repository names, branch names, titles, URLs) is validated like user input: `fullName` segments
  `[A-Za-z0-9_][A-Za-z0-9._-]*`, branch names through `git check-ref-format --branch` and no leading `-`, numbers as
  integers. A PR branch named `--upload-pack=x` or `refs/../../x` is listed with `branch: null` and refused on
  checkout. Clone URLs are built, not taken from the provider.
- Clone: `https` only (`GIT_ALLOW_PROTOCOL=https:ssh` also binds git itself), credentials refused in the URL, run
  outside any repository with `core.hooksPath` set to an empty folder (no hook runs, the user's own included),
  `--no-recurse-submodules` with `submodule.recurse=false`, `core.fsmonitor=false`, `core.protectNTFS/HFS`; the new
  repository's config is only what `git clone` writes (`core.*`, `remote.origin.*`, `branch.<default>.*`). From then
  on it's a data folder like any other, with git-api.md's protections.
- Pushes are never forced; checkout of a request fetches with a `+` refspec only into remote-tracking refs or
  ApiMan's own `refs/apiman/pull/<N>`, never into a local branch.

### Tested (`test_hosting.py`)

A fake GitHub (Enterprise-style) and a fake GitLab on `http.server`, serving the API and git (`git http-backend`),
both demanding the token; a fake credential helper in a temporary `GIT_CONFIG_GLOBAL` (`GIT_CONFIG_NOSYSTEM=1`), so
the real keychain is never used; loopback hosts allowed only through `gitrepo.ALLOW_LOCAL_REMOTES`, which tests set
and production rules are checked with it off. Covered: settings validation and only-known-hosts; no-helper
detection; PAT validation and scope reporting (classic, missing scope, fine-grained, GitLab partial and full);
sign-out; device flow pending → early poll answered locally → slow_down (new interval) → done, plus expired, denied,
code expiry, no client id; repository paging, search and hostile names; create and duplicate; publish; clone as a
job through the helper (switch to it, hooks not run, submodule not fetched, config only git's, signed out → `auth`
with nothing left, validation, production https-only, run going); remotes with credential/`ext::`/option URLs;
propose happy path (body untouched) and a failure at each step with `completed`, then recovery; PR/MR list and
checkout (same repo, fork read-only, local changes refused, hostile branch names refused); sync merge+push,
conflict hand-off, auto diverged/fast-forward/run going; a redirect to another server refused with nothing sent
there; an oversized answer; and a sentinel token across every route's success and failure paths, with the
provider echoing the Authorization header back: never in an answer, job, error, git command line or environment,
the settings file or the data folder; every route without the session token.

### Not verified

- Real providers: the shapes were checked against GitHub's public API (repository and pull request objects,
  `Link` paging); GitLab, device flow, scope headers and fine-grained tokens against their documentation only.
- Windows: written for it (no shell in ApiMan's code; the fake helper is run by Git for Windows' `sh`), unverified
  until CI runs: the helper command quoting, `git http-backend` in the fake server, Git Credential Manager honouring
  `credential.interactive=false` for `fill` (if it shows a window anyway, the call waits up to 30 s).
- macOS Keychain may ask "allow access" for a credential another app stored; that dialog is the OS's.
- `credential.useHttpPath=true` for a host (per-repository credentials) isn't handled: ApiMan stores and asks per
  host.
