# ApiMan's MCP server

ApiMan is an [MCP](https://modelcontextprotocol.io) server: an AI app (Claude, Cursor, VS Code, Codex…) can list your
collections and environments, send saved requests, run Robot Framework projects and read runs. The code is the
`backend/mcp/` package. Python standard library only.

Contents: [Run it](#run-it) · [What it offers](#what-it-offers) · [Protocol](#protocol) · [Transports and auth](#transports-and-auth) ·
[Masking](#masking) · [Adding tools](#adding-tools) · [AI apps](#ai-apps) · [Routes](#routes-for-the-page) ·
[The "Connect an AI app" screen](#the-connect-an-ai-app-screen) · [Desktop app and Windows](#desktop-app-and-windows) ·
[How it was checked](#how-it-was-checked) · [Open questions](#open-questions)

## Run it

| How | Command | Needs |
|---|---|---|
| The desktop app, over stdio | `ApiMan.app/Contents/MacOS/ApiMan mcp [--data DIR]` · `ApiMan.exe mcp [--data DIR]` | nothing else: no Python, no repository, ApiMan doesn't have to be open |
| A checkout, over stdio | `python3 mcp_server.py [--data DIR]` (also `python3 server.py mcp`) | Python 3.11+ |
| Over HTTP | `http://127.0.0.1:<port>/mcp` with `Authorization: Bearer <MCP token>` | ApiMan open; the token is under *Connect an AI app* (`GET /api/mcp`) |
| Set it up in an AI app | `ApiMan mcp-install <app>` · `ApiMan mcp-install all` · `--list` · `--uninstall` · `--http` | see [AI apps](#ai-apps) |

Without `--data`, the desktop app's folder is used (Settings → Data), so the server follows it when you change it.

`mcp_server.py` is kept as the entry point existing configurations point at; it only calls `backend.mcp.stdio.main`.

## What it offers

**Tools** (`backend/mcp/tools_core.py`). Each has a JSON Schema for its input, annotations, and where its result is an
object, an output schema.

| Tool | Does | Read-only | Reaches beyond ApiMan's data |
|---|---|---|---|
| `list_collections`, `list_requests`, `list_environments` | collections, their requests, environments with variable **names** | yes | no |
| `send_request` | sends a saved request with an environment's variables and the request's auth | no | yes |
| `send_http` | sends a one-off request | no | yes |
| `list_robot_projects` | Robot projects: suites, tests, tags, the variables they need | yes | no |
| `run_robot` | runs a project, suite, test or tags and waits for the result (cancellable, reports progress) | no | yes |
| `list_runs`, `get_run` | recent runs and one run's result | yes | no |

`send_request`'s extra `variables` are as strict as before: plain text only (no `{` or `}`), never a variable the
request's auth or a secret depends on (followed through saved values), and never a change of scheme, host or port.

**Full access** (`tools_edit.py`, `tools_import.py`, `tools_run.py`, `tools_git.py`, `tools_more.py`). With these an assistant can set an
API up from nothing, run it, and share it through git, with no cloud account.

| Area | Tools | Marked destructive (the AI app asks first) |
|---|---|---|
| Collections and folders | `create_collection`, `create_folder`, `set_collection_auth`, `import_collection`, `import_openapi`, `import_curl` | `delete_collection`, `delete_folder` |
| Requests | `get_request`, `save_request` (creates, or changes only the fields given: method, URL, headers, body, form, GraphQL, auth, description, pre-request script, tests, name) | `delete_request` |
| Environments and variables | `create_environment`, `get_variables`, `set_variable` (environment, Globals or collection) | `delete_variable`, `delete_environment` |
| Running | `run_collection`: the app's own runner, with scripts, tests, values carried between requests, a data file, iterations | `run_collection` (it sends real requests) |
| Git | `git_status`, `git_init`, `git_diff`, `git_log`, `git_commit`, `git_branches`, `git_create_branch`, `git_switch`, `git_pull` | `git_push`, `git_discard`, `open_pull_request` |
| Mocks, monitors, settings | `start_mock`, `stop_mock`, `list_mocks`, `list_monitors`, `create_monitor`, `get_settings`, `set_git_layout`, `convert_layout` | `delete_monitor` |

**Its limits**, which hold whatever an assistant asks for:

- **No secret is ever read back.** `get_variables` returns a value only for a variable that is neither marked Secret
  nor named like one; `get_request` shows a credential as its `{{variable}}` or as `•••`; and the central masking
  still runs on every result. `set_variable` can write a secret (write-only). Its description tells the assistant to
  prefer having the user type secrets into ApiMan, so they never pass through the conversation at all.
- **Credentials in a request are placeholders.** `save_request`, `create_folder` and `set_collection_auth` refuse an
  auth token, password or key, a secret-looking header (`Authorization`, `X-Api-Key`, `Cookie`…), a secret-looking
  query parameter or form field, or `user:password@` in a URL, unless the value is a `{{variable}}`. The value belongs
  in an environment, where it is masked and (in the git layout) kept out of git.
- **Scripts stay in the sandbox.** `run_collection` starts ApiMan's own headless runner (`ApiMan run …`), so scripts
  execute in the same sandboxed browser worker as in the app, under the same destination rules. It needs Chrome,
  Chromium or Edge on the computer. `send_request` still doesn't run scripts.
- **Git is the app's guarded git.** The tools call the same functions as the Changes screen: nothing a repository
  configures can make git run a program, tokens stay in git's credential helper, a push is never forced, and a branch
  or file name can't become a git option. `open_pull_request` needs the user signed in to the host in ApiMan.
- **Imports keep the rule.** `import_openapi` (OpenAPI 3 or Swagger 2.0, JSON or YAML, as text or the path of a
  `.json`/`.yaml`/`.yml` file) and `import_curl` are Python ports of the page's own importers (`js/openapi.js`,
  `js/yaml.js`, `js/curl.js`), so the result is the same collection a person would get. A spec's sign-in becomes
  variables to fill in (`{{bearerToken}}`, `{{apiKey}}`). A token, password or key found in a cURL command (a secret
  header, `-u`, a secret query parameter, form field or JSON field) is taken out: its value is saved as a secret
  variable on the collection (or in the environment named) and the request uses `{{its name}}`. A file that isn't a
  spec is refused without a word of its content.
- **Ask in ApiMan first** (`approvals.py`; off unless switched on in the AI dialog). With it on, a tool marked
  destructive doesn't run until the person at the computer allows it in ApiMan's window: the question shows the tool
  and its arguments (masked), waits two minutes, and "no", no answer, or ApiMan not being open all mean it is not
  done. The switch is kept in `~/.apiman-mcp.json`, outside the data folder, so a cloned folder can't turn it off. It
  guards against an assistant that is too eager; it is not a wall against a program that already has the user's
  files (an agent with a shell can edit the data folder directly).
- **Caution marks.** Every tool that deletes, discards, publishes or sends for real is annotated
  `destructiveHint: true` and says "ask the user first" in its description; read-only tools are marked read-only.
  Whether a prompt appears is the AI app's decision: the annotation is a hint the protocol gives it, not a lock.

**Not available through MCP** (and why): OAuth 2.0 sign-in (needs a browser window: sign in once in ApiMan), form-data
file uploads, generating docs (that converter is in the page's JavaScript), network settings (certificates and proxy), switching the
data folder, monitor run results (they need a CI token per request), resolving git merge conflicts.

**Resources** (`resources.py`), read-only and masked:

| URI | Content |
|---|---|
| `apiman://collections` | the collections with their request counts |
| `apiman://collections/{id}` | one collection's outline: folder, method, URL, header names (secret-looking values hidden), body, the kind of auth; never credentials |
| `apiman://environments` | environments and variable names; never values |
| `apiman://robot/projects` | Robot projects with suites, tests and tags |
| `apiman://runs`, `apiman://runs/{id}` | recent runs, and one run's result |

**Prompts** (`prompts.py`): `test_collection` (collection, environment?), `investigate_failing_run` (run?: the newest
failed run), `explain_request` (collection, request).

## Protocol

Checked against the specification at modelcontextprotocol.io on 2026-11-29: the current revision is **2026-07-28**, the
one before it **2025-11-25**. They differ in kind, so the server speaks both eras side by side (`protocol.py`):

- **2026-07-28 is stateless.** There is no `initialize`, no session and no `ping`. Every request names its protocol
  version and the client's capabilities in `params._meta`; `server/discover` says what the server is.
- **2025-11-25 and earlier** (2025-06-18, 2025-03-26, 2024-11-05) start with an `initialize` handshake.

A request is served as 2026-07-28 when its `_meta` carries that version, and by the handshake rules otherwise. Nothing
is remembered between requests in either case.

### Implemented

| Feature | 2026-07-28 | Handshake revisions |
|---|---|---|
| Version negotiation | per request; an unknown version gets `-32022` with `data.supported` and `data.requested`; `server/discover` lists every supported version | `initialize` answers with the client's version when supported, else the newest handshake revision (2025-11-25) |
| Required `_meta` | a missing `protocolVersion` or `clientCapabilities` is `-32602` | n/a |
| Results | `resultType: "complete"` and `_meta["io.modelcontextprotocol/serverInfo"]` on every result | plain results |
| Caching hints | `ttlMs` and `cacheScope` on `server/discover`, the three lists, `resources/templates/list` and `resources/read` | n/a |
| `tools/list`, `resources/list`, `resources/templates/list`, `prompts/list` | paged with an opaque cursor, in the same order every time; a bad cursor is `-32602` | same |
| `tools/call` | text plus `structuredContent` (any JSON value) | text plus `structuredContent` when the result is an object |
| Tool errors | a failed call or bad arguments: `isError: true` with a message the model can act on; an unknown tool: `-32602` | same |
| `resources/read` | a missing resource is `-32602` with `data.uri` | `-32002` with `data.uri` |
| `prompts/get` | unknown prompt or missing argument: `-32602` | same |
| `ping` | removed from the protocol: `-32601` | `{}` |
| Cancellation | stdio: `notifications/cancelled`; HTTP: closing the response stream. The call stops (a Robot run is stopped) and nothing more is sent for it | stdio and HTTP: `notifications/cancelled` (HTTP: in the same session) |
| Progress | `notifications/progress` for a request that sent a `progressToken` (`run_robot`) | same |
| `subscriptions/listen` | acknowledged with nothing subscribed, open until the client ends it (see below) | n/a |
| JSON-RPC errors | `-32700` parse, `-32600` invalid request (a batch, a null id, not 2.0), `-32601`, `-32602`, `-32603` | same |
| Unknown notifications, stray responses | ignored | ignored |

### Deliberately left out

| Feature | Why |
|---|---|
| List-change and resource-update notifications | The lists change only when the data folder does; clients go by `ttlMs` (5 s for resources). `subscriptions/listen` is answered so a client that opens one isn't refused, but it honours no notification type. |
| Multi round-trip requests (elicitation, `input_required`) | No tool needs to ask the user anything mid-call yet. A result is always `complete`. |
| Sampling, roots, logging | Deprecated in 2026-07-28. Diagnostics go to stderr. |
| `completion/complete` | Not declared; prompt arguments are free text and errors name the valid values. |
| Tasks extension, MCP Apps, `x-mcp-header` | No long-running handles beyond a blocking `run_robot`; no parameter needs mirroring into a header. |
| The MCP OAuth authorization framework | The server is local and single-user: a static bearer token (below). |
| HTTP+SSE (2024-11-05's transport), the standalone GET stream, resumable streams, JSON-RPC batches | Deprecated or removed; a GET to `/mcp` is 405. |
| Images, audio, embedded resources in results | Tools return text and JSON. |

## Transports and auth

**stdio** (`stdio.py`). One JSON message per line, always UTF-8 whatever the system encoding. Requests run on their own
threads (8 at a time), so a cancellation is read while a call runs. Anything a library prints goes to stderr, never into
the protocol. When stdin closes, calls already running may answer (10 s), then the server exits and stops its runs.

**Streamable HTTP** (`http.py`), `POST /mcp` on the app's own server, which listens on 127.0.0.1 only.

- **Who may call.** The request must pass the server's Host check (DNS rebinding) and Origin check (only ApiMan's own
  origin, or no Origin: a browser page from anywhere else gets 403), then carry `Authorization: Bearer <MCP token>`:
  missing or wrong is 401 with `WWW-Authenticate: Bearer`.
- **The MCP token** is separate from the page's session token (which never works on `/mcp`, and the MCP token never
  works on `/api`). It is made on first use, kept in `~/.apiman-mcp.json` (owner-only, written by rename), stays the
  same across launches, and is replaced by `POST /api/mcp/token/rotate`, which also ends open sessions. It lives outside
  the data folder so nothing imported or cloned can plant one.
- **2026-07-28 requests** must send `MCP-Protocol-Version`, `Mcp-Method` and, for `tools/call`, `prompts/get` and
  `resources/read`, `Mcp-Name` (plain or `=?base64?…?=`), each equal to the body: otherwise 400 with `-32020`. An
  unsupported version or a missing `_meta` field is 400, an unknown method 404; other errors are JSON-RPC errors in a
  200. No session id is minted or read.
- **Handshake clients**: `initialize` returns an `Mcp-Session-Id`; later requests must send it (400 without one, 404
  for an unknown one, so the client initializes again); `DELETE /mcp` ends it. A `MCP-Protocol-Version` header, when
  sent, must be a supported version. Notifications are answered 202.
- **Long calls.** A call that takes over a second is answered as an event stream when the client accepts one:
  progress notifications, a comment line every 10 s, then the result. Closing the stream cancels the call. Every
  request has its own thread, so a slow tool never holds up the page's requests or another client.

## Masking

Every tool result, resource and prompt passes through `context.Masker` in `protocol.py` before it leaves, whatever
produced it. A tool module cannot skip it.

- Replaced with `•••` in every string: each secret value saved in the data folder (Secret-type variables of every
  environment, Globals and collection from 4 characters; variables with a secret-looking name from 8; credentials
  written into a collection's auth), in plain, URL-encoded, JSON-escaped and HTML-escaped form, plus every value the
  handler named with `ctx.hide(value)` (`send_request` names the resolved credentials of the request it sent).
- Blanked by name: a string under a key that looks secret (`password`, `token`, `api_key`, `authorization`, `cookie`…).
- Error messages go through the same replacement.

The lengths keep an ordinary value ("dev", "300") under a secret-looking name from being blanked everywhere.

## Adding tools

Add `backend/mcp/tools_<name>.py`. It is imported when the server starts (every `tools_*.py`, in name order) and its
tools appear in `tools/list`; nothing else changes, and the desktop build bundles it (`--collect-submodules backend.mcp`).

```python
"""Tools for …"""
from .registry import obj, text, tool
from .tools_core import walk

@tool("count_requests", "How many requests a collection has.",
      input=obj(required=["collection"], collection=text("Collection name or id")),
      output={"type": "object", "properties": {"requests": {"type": "integer"}}},
      title="Count requests", read_only=True, open_world=False)
def count_requests(ctx, args):
    _, col = ctx.app.find_collection(args.get("collection"))   # ValueError -> an error the assistant reads
    return {"requests": sum(1 for _ in walk(col.get("item")))}
```

- **Declaration.** `name` (letters, digits, `_ - .`), a description written for the model, `input` (a JSON Schema
  object; `obj()` builds one that allows no other properties), optional `output` (a schema for an object result),
  `title`, and the annotations: `read_only` (→ `readOnlyHint`), `destructive` (default true when not read-only),
  `idempotent`, `open_world` (default true: it reaches the network or other programs).
- **Handler.** `handler(ctx, args)`. `ctx.app` is the data folder (`context.ApiMan`: `stores`, `root`,
  `find_collection`, `env_values`…). Arguments are already checked against the schema (required, unknown, type, enum).
  Return any JSON value. Raise `ValueError` with a message the model can act on.
- **Secrets.** The result is masked for you. If the handler used a secret that isn't saved as one (a resolved
  credential, a value read from elsewhere), name it: `ctx.hide(value)`.
- **Long work.** Check `ctx.cancelled` (an Event) or call `ctx.check()` in loops; report `ctx.progress(done, total, message)`.
- **Resources and prompts** are declared the same way with `@resource(uri, name, description, template=…, list=…)`
  and `@prompt(name, description, arguments=[…])` (see `resources.py`, `prompts.py`).
- **Don't** import `http_handler`, keep state in the module (the protocol is stateless: pass an id back to the client
  instead), or print to stdout.

## AI apps

`backend/mcp/clients.py`. Checked against each app's documentation on 2026-11-29. Where the documentation names a
file, ApiMan edits it; where it doesn't, ApiMan writes nothing and offers the app's own link or command.

| App (`id`) | What ApiMan does | Where, per system | Entry | Source |
|---|---|---|---|---|
| Claude Desktop (`claude-desktop`) | edits the file; also offers an extension bundle | macOS `~/Library/Application Support/Claude/claude_desktop_config.json` · Windows `%APPDATA%\Claude\claude_desktop_config.json` · Linux `$XDG_CONFIG_HOME/Claude/…` or `~/.config/Claude/…` | `mcpServers.apiman = {command, args}` (stdio only) | [connect-local-servers](https://modelcontextprotocol.io/docs/develop/connect-local-servers); the Linux path also in VS Code's [reference](https://code.visualstudio.com/docs/copilot/reference/mcp-configuration) |
| Claude Code (`claude-code`) | runs `claude mcp add-json apiman '<json>' --scope user` (and `claude mcp remove apiman --scope user`) | Claude Code's own `~/.claude.json`, which ApiMan never writes: the docs describe the command, not the file's user-scope layout | `{type: "stdio", command, args}` or `{type: "http", url, headers}` | [code.claude.com/docs/en/mcp](https://code.claude.com/docs/en/mcp) |
| Cursor (`cursor`) | edits the file; install link | `~/.cursor/mcp.json` on every system | `mcpServers.apiman = {type: "stdio", command, args}` or `{url, headers}` | [cursor.com/docs/context/mcp](https://cursor.com/docs/context/mcp), [install links](https://cursor.com/docs/context/mcp/install-links) |
| VS Code / GitHub Copilot (`vscode`) | edits the file | `$COPILOT_HOME/mcp-config.json`, or `~/.copilot/mcp-config.json` | `mcpServers.apiman = {type: "stdio", command, args, tools: ["*"]}` or `{type: "http", url, headers, tools}` | [MCP configuration reference](https://code.visualstudio.com/docs/copilot/reference/mcp-configuration) |
| Windsurf / Devin Desktop (`windsurf`) | edits the file | macOS and Linux `$XDG_CONFIG_HOME/devin/mcp_config.json` or `~/.config/devin/mcp_config.json` · Windows `%APPDATA%\devin\mcp_config.json` | `mcpServers.apiman = {command, args}` or `{serverUrl, headers}` | [docs.devin.ai … cascade/mcp](https://docs.devin.ai/windsurf/plugins/cascade/mcp) |
| Zed (`zed`) | edits the file (JSON with comments) | macOS `~/.config/zed/settings.json` · Linux `$XDG_CONFIG_HOME/zed/settings.json` or `~/.config/zed/…` · Windows `%APPDATA%\Zed\settings.json` | `context_servers.apiman = {command, args, env}` or `{url, headers}` | [zed.dev/docs/ai/mcp](https://zed.dev/docs/ai/mcp), [configuring Zed](https://zed.dev/docs/configuring-zed) |
| Gemini CLI (`gemini-cli`) | edits the file | `~/.gemini/settings.json` | `mcpServers.apiman = {command, args}` or `{httpUrl, headers}` | [mcp-server.md](https://github.com/google-gemini/gemini-cli/blob/main/docs/tools/mcp-server.md), [configuration.md](https://github.com/google-gemini/gemini-cli/blob/main/docs/reference/configuration.md) |
| OpenAI Codex CLI (`codex`) | edits the file (TOML) | `~/.codex/config.toml` | `[mcp_servers.apiman]` `command`, `args`, or `url`, `http_headers` | [developers.openai.com/codex/mcp](https://developers.openai.com/codex/mcp) |
| LM Studio (`lm-studio`) | install link only | its docs name no path for `mcp.json` (only *Program → Install → Edit mcp.json*) | link: `lmstudio://add_mcp?name=apiman&config=<base64 JSON>` | [lmstudio.ai/docs/app/mcp](https://lmstudio.ai/docs/app/mcp), [deeplink](https://lmstudio.ai/docs/app/mcp/deeplink) |
| Cline (`cline`) | edits the CLI's file | `~/.cline/data/settings/cline_mcp_settings.json`, or `$CLINE_MCP_SETTINGS_PATH`. The editor extension's file has no documented path: paste the entry under *MCP Servers → Configure → Configure MCP Servers* | `mcpServers.apiman = {command, args, disabled: false, autoApprove: []}` or `{type: "streamableHttp", url, headers, …}` | [docs.cline.bot](https://docs.cline.bot/mcp/configuring-mcp-servers) |
| ChatGPT (`chatgpt`) | instructions only | none: its connectors are called from OpenAI's servers and need a public HTTPS address. ApiMan listens on this computer only, on purpose | none | [platform.openai.com/docs/mcp](https://platform.openai.com/docs/mcp) |

Things that changed since older guides, as the documentation stood on the day it was checked:

- **VS Code** now reads Copilot's own `mcp-config.json` (top-level `mcpServers`). The profile `mcp.json` / `.vscode/mcp.json`
  (`servers` format), `code --add-mcp` and the `vscode:mcp/install` link belong to the "Local harness", which the docs
  mark deprecated and due for removal in February 2027; the install link no longer appears in them. ApiMan writes the
  current file and offers no VS Code link.
- **Windsurf** is documented under Devin Desktop. The file Cascade opens is `~/.config/devin/mcp_config.json`;
  `~/.codeium/windsurf/mcp_config.json` is now only a discovery source for the editor.
- **Claude Desktop** has a Linux build, with its config under `~/.config/Claude`.

**One-click mechanisms**

- Cursor: `cursor://anysphere.cursor-deeplink/mcp/install?name=apiman&config=<base64 of the entry>`.
- LM Studio: `lmstudio://add_mcp?name=apiman&config=<base64 of the entry>`.
- Claude Desktop: `GET /api/mcp/clients/claude-desktop/bundle` returns `ApiMan.mcpb`, an extension bundle
  ([format](https://github.com/modelcontextprotocol/mcpb/blob/main/MANIFEST.md)): a `manifest.json` (`manifest_version`
  0.3, `server.type: "node"`) and a 7-line `server/index.js` that starts this computer's ApiMan (`ApiMan mcp`) and
  connects its stdio. It contains no copy of ApiMan, only where this one is installed, so it is made on the computer
  it is for. Not tried in Claude Desktop itself (see [Open questions](#open-questions)).

**How a file is changed** (`configfiles.py`)

- Only ApiMan's entry is touched, as text: other servers, comments, key order and indentation stay byte for byte.
  JSON, JSON with comments and trailing commas, and TOML (`[table.key]` blocks with their sub-tables) are handled.
- The result is parsed and compared before writing: everything except ApiMan's entry must equal what was there. A
  plain JSON file that can't be edited in place is rewritten whole; a file with comments, invalid JSON or TOML, a root
  that isn't an object, or an inline TOML table for our entry is left alone with an error that says why.
- Installing again writes nothing (same bytes, same mtime). Uninstalling returns the file to what it was.
- The original is copied to `<name>.apiman-backup` before the first change, once.
- Writes go to a temporary file in the same folder and replace the original in one step. The file keeps its mode; a
  new one is owner-only (0600).
- If the file, or a folder above it, is a link that resolves outside the folder the app's configuration belongs under
  (the home folder, `%APPDATA%`, `$XDG_CONFIG_HOME`), nothing is written. A link that stays inside (dotfiles in the
  home folder) is followed and stays a link.

**What is written.** The command is this computer's ApiMan: the desktop app's executable with `mcp`, or
`python3 …/mcp_server.py` from a checkout. `--data` is added only when the folder isn't the desktop app's default.
With `transport: "http"` the entry is the running app's URL and `Authorization: Bearer <MCP token>`: it works only
while ApiMan is open, on that port, until the token is rotated, and it stores the token in the AI app's config, so
stdio is the default.

**Detection.** "Installed" means the app's configuration folder exists (or its command is on PATH). "Configured"
means its file has an `apiman` entry; "up to date" means that entry is what ApiMan would write now. For Claude Code
the entry is read (never written) from the top-level `mcpServers` of `~/.claude.json` (or `$CLAUDE_CONFIG_DIR/.claude.json`).
That layout is not documented; it is what Claude Code 2.1.332 wrote in the session's test.

## Routes for the page

All under `/api`, so they need the page's session token like every other route. Errors are `{"error": "…"}` with 400.

| Route | Answer |
|---|---|
| `GET /api/mcp` | `{name, title, version, protocolVersions[], tools, destructiveTools[], askFirst, http: {url, token, header: "Authorization"}, stdio: {command, args[]}}` |
| `PUT /api/mcp/settings` (body `{"askFirst": bool}`) | the same, with the switch as set |
| `GET /api/mcp/approvals` | `{askFirst, pending: [{id, tool, title, details: [{name, value}], secondsLeft}]}`: the calls waiting for a yes, oldest first |
| `POST /api/mcp/approvals/<id>` (body `{"allow": bool}`) | `{answered}` (false: it had already ended) |
| `POST /api/mcp/token/rotate` (body `{}`) | the same, with a new token; open HTTP sessions end |
| `GET /api/mcp/clients` | `{clients: [client…]}`, in the order of the table above |
| `POST /api/mcp/clients/<id>/install` (body `{}` or `{"transport": "stdio" \| "http"}`) | the client's new state plus `changed` (false: it was already set up, nothing written) and `backup` (path, or null) |
| `POST /api/mcp/clients/<id>/uninstall` (body `{}`) | the same |
| `GET /api/mcp/clients/claude-desktop/bundle` | `ApiMan.mcpb` (`application/zip`, as a download) |

A `client`:

```json
{"id": "cursor", "name": "Cursor", "method": "file", "docs": "https://cursor.com/docs/context/mcp",
 "installed": true, "configured": true, "upToDate": true, "transport": "stdio",
 "path": "/Users/me/.cursor/mcp.json", "transports": ["stdio", "http"],
 "snippet": "{\n  \"mcpServers\": {…}}", "httpSnippet": "…", "link": "cursor://…",
 "note": "Cursor picks it up at once: Settings → MCP shows ApiMan.", "problem": "…only when the file can't be read"}
```

`method` is `file` (ApiMan edits the file), `command` (Claude Code: also `command`, the line it runs, and `available`,
whether `claude` is on PATH), `link` (LM Studio) or `manual` (ChatGPT). `snippet` is what to paste by hand.

## The AI dialog

`js/ai-ui.js`, opened from the command palette ("Connect an AI app", "AI models") and from Settings → Data. Two tabs.

**AI apps.** A row per app from `GET /api/mcp/clients`: *Found* / *Not found* with **Set up**, *Set up* with
**Remove** (asks first), *Out of date* with **Update**, *By link* (LM Studio) with **Add**, *Can't connect* (ChatGPT)
with the reason. Then the "Ask me in ApiMan before anything is deleted, discarded or pushed" switch; *Set up by
hand* (pick an app and how it reaches ApiMan, copy the entry or the command, download Claude Desktop's `.mcpb`); and
*Over HTTP* (the address, the token with show and copy, **New token** after a confirmation).

**The question.** While the switch is on the page asks `GET /api/mcp/approvals` every 2 seconds and shows the oldest
waiting call as a confirmation ("Allow: Delete a request?", its arguments, **Don't allow** focused). It never replaces
a dialog the user is in: it says so in a toast and waits for that dialog to close.

**AI models.** The providers of `docs/ai.md`: add one, its state (*Answering*, *Ready*, *No key*, *Not running*),
**Test**, its model (the provider's own list is offered once it can answer), add / replace / remove its key, which
provider does which task, the per-feature switches and "Hide secrets before anything is sent" (switching that off
asks first).

## Desktop app and Windows

- `ApiMan mcp` and `ApiMan mcp-install` are handled in `backend/main.py` before anything else starts: no window, no
  HTTP server, no update check.
- The build collects every `backend.mcp` module by name (`tools/build_desktop.py`), since tool modules are found at
  run time, not through an import.
- `tools/ci_built_app.py` starts the **built** app on macOS and Windows and speaks MCP with it: `initialize`,
  `server/discover`, `tools/list` and a call, over stdio (`ApiMan mcp`, started with pipes) and over HTTP with the
  token from `/api/mcp`; it also checks 401 without a token and that the app names itself as the stdio command.

**Windows stdio.** The Windows build is a PyInstaller `--windowed` executable (GUI subsystem). PyInstaller's
documentation says `sys.stdin`, `sys.stdout` and `sys.stderr` are `None` in such a build
([Common Issues and Pitfalls](https://pyinstaller.org/en/stable/common-issues-and-pitfalls.html)), as with `pythonw.exe`.
The pipes an MCP client passes still exist as the process's standard handles, so `stdio.py` takes them from
`GetStdHandle` when Python left the streams unset. CI starts the built Windows app exactly as an MCP client does (pipes for stdin and
stdout, no console, `CREATE_NO_WINDOW`) and completes `initialize`, `server/discover`, `tools/list` and a tool call over
them (first green run: Actions run 46237335016, windows-latest). So stdio works from the one windowed executable and
**no separate console launcher is built**. Started by a double-click with no pipes at all, `ApiMan mcp` exits with code 2.

`mcp-install` prints its result; started from a terminal, the windowed app attaches to that terminal's console to do
so (the prompt returns first, as with any GUI program).

## How it was checked

- `python3 test_server.py` runs `test_mcp.py`: the protocol over stdio and over HTTP with one shared set of tests
  (versions, lists and paging, calls, errors, resources, prompts, masking), cancellation and progress on each, HTTP
  auth (401, 403, the token file's mode, rotation), headers, sessions, a slow call that doesn't block `/api/info`, and
  the installers for every app and system against temporary home folders (a fake `Env`; the real home is never read).
- The official clients, run in the session against this server on 2026-11-29:
  - Python SDK `mcp` 2.3.0, `Client(mode="auto")` (2026-07-28 through `server/discover`) and `mode="legacy"`
    (2025-11-25 through `initialize`), over stdio and Streamable HTTP: list and call tools (masked result, structured
    content, a tool error, an unknown tool), list and read resources and templates, list and get prompts. All passed.
  - TypeScript SDK `@modelcontextprotocol/sdk` 1.32.2 (handshake revisions only), over stdio and Streamable HTTP:
    the same, plus `ping` and the `-32002` code for a missing resource. All passed.
  - **Claude Code 2.1.332**, in an isolated config folder: `mcp-install claude-code` added ApiMan, `claude mcp list` reported it
    Connected over stdio and over HTTP with the bearer header, and a headless `claude -p` run used the tools to send a
    saved request with a secret variable: it saw status 200 and the credential only as `•••`.
  - MCP Inspector 2.17.0 in CLI mode: `tools/list` over stdio and `tools/call` over HTTP with the bearer header. Both answered.

## Open questions

1. **Claude Desktop extension bundle.** Built to the published manifest format but not installed in Claude Desktop
   (none in the session). Worth one manual try on macOS and Windows before the screen offers it.
2. **Claude Code status.** Reading `~/.claude.json` for "is it set up" relies on an undocumented layout. The
   alternative is running `claude mcp get apiman` on every refresh (about a second each).
3. **HTTP status for `-32602`.** The specification fixes 400 for version, header and missing-`_meta` errors and 404 for an
   unknown method. For other errors (an unknown tool) it is silent; they are answered 200 with the JSON-RPC error.
4. **Change notifications.** If the page should make AI apps refresh at once when collections change,
   `subscriptions/listen` can be given `resourcesListChanged` from the data folder's change signature.
5. **Token per data folder?** One MCP token per user account today. A token per data folder would let an AI app be
   tied to one folder over HTTP.
6. **Asking before sending.** `send_request` and `send_http` rely on the AI app's own confirmation prompt (they are
   annotated as not read-only, open-world). A setting "ask in ApiMan before an assistant sends" would need the page.
