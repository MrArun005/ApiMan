# Postman Collection v3 ("Native Git") on disk

What `backend/postman_v3.py` reads and writes, field by field, and how sure we are of each. How the server uses it is at the end: [In ApiMan](#in-apiman).

Postman publishes no field-level reference. The [schemas overview](https://learning.postman.com/latest-v-12/docs/use/use-collections/collections-schemas) gives only the layout. Everything below comes from three other sources:

- **Real repos.** 14,306 Postman files from 329 public GitHub repositories, collected 2026-11-29 with `gh`.
- **The Postman CLI.** The "V3 YAML Schema" text embedded in the CLI binary `@postman/pm-bin-macos-arm64` 1.95.0, which `postman-cli` on npm installs. The binary was read as text and never run. It bundles `@postman/v3.serialize` 0.13.0, `@postman/yaml-serialize` 0.1.0 and `@postman/v3.export` 0.5.5, and none of these are published on npm.
- **The `yaml` npm package** 2.8.x, by eemeli, which the CLI bundles and whose output matches the files.

Status words:

- **confirmed**: seen in files written by the Postman app. The source is cited as `owner/repo: path`.
- **CLI doc**: stated by the CLI's embedded schema text but not seen in real files.
- **fixture**: seen only in other API clients' test fixtures (restura, wirebench, testnizer, postly, preman-cli). These show a shape someone expects, not what Postman writes.
- **inferred**: no evidence. The module takes the most conservative choice and says what it is.

The corpus mixes three kinds of writer:

- **The Postman app.** Fixed key order, double quotes (or single quotes in some versions), and lines folded at 80 characters.
- **AI agents and hand edits.** These follow the CLI doc: single quotes everywhere, `method` before `url`, list forms.
- **Other tools' fixtures.**

The writer below is modelled on the app. Files written by the other two kinds are kept as they are by the rules in [Minimal diffs](#minimal-diffs).

## Layout

| Path | What | Status |
|---|---|---|
| `postman/collections/<Collection>/` | one collection | confirmed (`083chandan/workslocal`, and every repo in the corpus) |
| `<dir>/.resources/definition.yaml` | collection or folder metadata, `$kind: collection` for both | confirmed. The CLI doc says it is optional, and 97 real definitions hold only `$kind`. |
| `<dir>/<Folder>/` | a folder. Its definition is optional. | confirmed |
| `<dir>/<Request>.request.yaml` | one request | confirmed |
| `<dir>/.resources/<Request>.resources/examples/<Example>.example.yaml` | saved responses for a request | confirmed (`083chandan/workslocal: postman/collections/WorksLocal API/Health/.resources/Health Check.resources/examples/200 OK.example.yaml`) |
| `<dir>/.resources/<Request>.resources/messages/*.message.yaml` | websocket messages | confirmed (`Fiqqar/Swift_Backend`). Not modelled and never touched. |
| `postman/environments/<Name>.environment.yaml` | environment | confirmed |
| `postman/globals/workspace.globals.yaml` | globals | confirmed |
| `.postman/resources.yaml` | workspace id, `cloudResources`, comments | confirmed. Not read or written. |
| `.yml` on input | accepted | CLI doc (its regexes are `\.request\.ya?ml$` and `definition\.ya?ml$`). Existing `.yml` names are kept, and new files are written as `.yaml`. |

The module reads files only by name pattern and `$kind`. A file it does not own is never modified, moved or deleted, except that it travels with its folder when the folder is renamed. Files it does not own include unknown `$kind`s (`mcp-request`, `websocket-request`, `grpc-request`, `graphql-request`), unknown file types, and the `messages` folders. Folders starting with `.` are skipped on read.

## Request file (`$kind: http-request`)

Key order as the app writes it (confirmed by key-sequence counts over all request files):
`$kind, name, description, url, method, headers, pathVariables, queryParams, body, auth, scripts, settings, examples, order`.

The writer keeps an existing file's key order and puts new keys in this order.

| Field | Shape | Status and evidence | v2.1 mapping |
|---|---|---|---|
| `$kind` | `http-request` | confirmed (9,987 files) | only these files become requests |
| `name` | string, written only when it differs from the file stem | confirmed (1,258 files with no `name`, e.g. `083chandan/workslocal`). The app sometimes writes it even when equal (`Simonsbs/ASPNETCORE-2026-04: Files Controller/Upload File.request.yaml`). | `item.name`. The writer drops `name` when it equals the stem, unless the file already had it. |
| `id` | string | fixture or agent only (`NathanaelDorsey/stormmarket`). The app writes no request ids. | `item.id` when present. Otherwise a derived id, see [Ids](#ids). Never added to a file. |
| `description` | string, often `>-` or `\|-` | confirmed (`zylooooo/Prompt-Patrol`) | `request.description` |
| `url` | string, may contain `{{var}}` and `:pathVar` | confirmed | `request.url`: a string, or `{raw, query, variable}` when there are path variables or the query list differs from the URL |
| `method` | string | confirmed | `request.method`, GET if absent |
| `headers` | **map** `{Name: value}` when every entry is a plain, unique key/value; otherwise a **list** of `{key, value, description?, disabled?}` | confirmed: map (`083chandan/workslocal`), list with `disabled: true` (`Jojo-Supawit/SwDevPrac-Hotel-Booking: …/Get Logged in User with Token.request.yaml`). The CLI has a `canCollapseToMap` function. | `request.header`. Extra entry fields such as `$type` are carried on the v2.1 entry. |
| `queryParams` | map or list as above. Values can be `null` or a number. | confirmed: map (`ZYDFry/SGI-SEGANDINA`), list with `disabled` and `value: null` (`DavidSanclementeRamos/ClinicaDefinitiva2: …/Usuario/Lista.request.yaml`), `$type` (`shba007/rune-infer`) | `url.query`. A string URL gets `queryParams` derived from its query string when a new file is written. |
| `pathVariables` | map or list. The list can carry `description` and `$type: ""`. | confirmed: map (`jarrynhallare/se_project_express`), list (`bcgov/nr-brmb-ast: farms-api-postman/…/Generic Codes/Get Code.request.yaml`) | `url.variable` |
| `body` | `{type, content}` | confirmed | `request.body`, see the next table |
| `auth` | `{type, credentials}` (one object at request level) | confirmed | `request.auth`, see [Auth](#auth) |
| `scripts` | list of `{type, code, language: text/javascript, packages?}`. Request types are `beforeRequest` and `afterResponse`. | confirmed (5,803 `afterResponse`, 884 `beforeRequest`). `packages` (`Tacktician/postair-weather-api: …/Metars/Retrieve METAR report.request.yaml`). | `event[]`: `prerequest`/`test`, `script.exec` as lines, `script.packages`. Unknown types are kept in the file. |
| `settings` | map. Seen: `followRedirects`, `disableUrlEncoding`, `disableCookies`, `disabledSystemHeaders` (list of lower-case names), `strictSSL`, `maxResponseSize`, `followOriginalHttpMethod`, `followAuthorizationHeader`. `settings: {}` is common. | confirmed (e.g. `Shrirang-Zend/Postman`, `Simonsbs/ASPNETCORE-2026-04: Land Marks Controller/Get Land Marks.request.yaml`). `maxRedirects` and `protocolVersion` are CLI doc only. No request timeout exists anywhere. | `item.protocolProfileBehavior`, same keys, with `disabledSystemHeaders` list ↔ `{name: true}` |
| `examples` | path string, normally `./.resources/<stem>.resources/examples` | confirmed. Variants: no `./` (78 files), Windows backslashes (`TusharSaini999/Resume-Saathi`, 19 files), several requests sharing one folder (`mohammada4raf/laravel-ecommerce-api`), and an inline list (postly fixture). | `response[]` read from that folder. The value is kept unless the request moves. A non-string value is left alone. A path leaving the collection is an error. |
| `order` | integer. Steps of 1000, or large 13–16 digit values. Ties occur. | confirmed (12,570 files, none fractional). The docs allow fractional values. | sibling position, see [Order](#order) |
| anything else | | | kept unchanged |

### Body

| `type` | `content` | Status | v2.1 |
|---|---|---|---|
| `json` | string | confirmed (3,526) | `mode: raw`, `options.raw.language: json` |
| `text` | string | confirmed (938) | raw, language `text` |
| `xml`, `html`, `javascript` | string | confirmed in example responses (`postman-cs/Cust-APOD-Onboarding`: xml; `Moamen-Tamer/gym-system`: html), fixture for requests | raw, with that language |
| `urlencoded` | map or list of `{key, value, description?, disabled?}` | confirmed: map (`bcgov/nr-brmb-ast`), list (`vihagaashan3-commits/TESTREPO`) | `mode: urlencoded` |
| `formdata` | list of `{key, type: text\|file, value \| src, contentType?, description?, disabled?}`. `src` is a list of absolute paths, `[]` or `''`. | confirmed (`Simonsbs/ASPNETCORE-2026-04: Files Controller/Upload File.request.yaml`, `shba007/rune-infer`) | `mode: formdata`. `src` is passed through as is. |
| `graphql` | `{query, variables}`, both strings | confirmed (`oliversteiner/mollo-planer`, `devwanji/banking-api-playwright-testing`) | `mode: graphql` |
| `file` | `{src}` | confirmed (`bcgov/nr-brmb-ast: …/Imports/Import BPU.request.yaml`) | `mode: file` |
| `none` | | fixture only. The app omits `body`. | no body. The writer omits `body`. |
| other values (`raw`, `application/json`) | | agent-invented | read as raw text and kept as written |

There is no `language` key on bodies (confirmed): the type carries it.

### Auth

| Shape | Status | v2.1 |
|---|---|---|
| request: `{type, credentials: {k: v}}` | confirmed: bearer (`DavidSanclementeRamos/ClinicaDefinitiva2`), basic (`chxei/shmessenger`), apikey `{key, value, in}` (`Tacktician/postair-weather-api`), jwt (`ahmadali-63/Company_Admin_Panel`), noauth (351 files, no `credentials`) | `{type, <type>: [{key, value, type}]}` |
| `credentials` as a list of `{key, value}` | agent files (`NathanaelDorsey/stormmarket`) | read. The map form is written when rebuilt. |
| `type: inherit` with `credentials: {id: <profile id>}` | confirmed (`matthiuwDev/API-GestionDeProyectos: …/Projects/Create Project.request.yaml`) | no `auth`, which is inherit in v2.1. The file keeps its `inherit` entry. |
| collection or folder: list of profiles `[{id, type, name, credentials, rules?: {url}}]` | confirmed (`083chandan/workslocal: API Keys/.resources/definition.yaml`, `CBIIT/HPC_DME_APIs`, `Tacktician/postair-weather-api`) | the first profile becomes the folder's `auth`. An edit updates that profile and keeps its `id`, `name` and `rules`. Other profiles are kept. |
| oauth2 | confirmed only as `{addTokenTo: header}` (`YoussefWaelMohamedLotfy/Brite-Task`). Full field sets come from fixtures. | credentials passed through key by key |
| digest, awsv4, hawk, ntlm, oauth1 | fixture only (`dipjyotimetia/restura`) | passed through key by key (inferred) |

Secret values in auth credentials are written as-is. Postman stores `{{vault:…}}` references there (`CBIIT/HPC_DME_APIs`). ApiMan should do the same and not save raw tokens into collections.

## Definition file (`.resources/definition.yaml`)

| Field | Shape | Status | v2.1 |
|---|---|---|---|
| `$kind` | `collection` for collection and folders | confirmed (2,054). Agent and fixture files also use `folder`, which is read the same way. | |
| `name` | only when it differs from the folder name | confirmed (`CBIIT/HPC_DME_APIs`) | `info.name` or folder `name` |
| `description` | string | confirmed (`083chandan/workslocal`) | `info.description` or folder `description` |
| `auth` | profile list or single object | confirmed (see Auth) | `auth` |
| `scripts` | as on requests, but types are prefixed `http:beforeRequest` and `http:afterResponse`. `grpc:beforeInvoke` also appears. | confirmed (`yaser2us/GCPro: …/Identity API/.resources/definition.yaml`, `083chandan/workslocal`) | `event[]`. The writer keeps the original type spelling, and new scripts get the `http:` prefix. |
| `variables` | map `{k: v}`, or list of `{key, value?, secret?, disabled?, description?, type?}` | confirmed: map (`yaser2us/GCPro`), list with `disabled` (`Jojo-Supawit/SwDevPrac-Hotel-Booking`), `secret: true` with **no `value`** (`Hendrich/newman`) | root `variable[]`. Secret becomes `type: secret`, value `''`. A value of type `secret` is **never written**. |
| `order` | folder position | confirmed | |
| comments | `#` lines | confirmed (`yaser2us/GCPro: Banking Balance V1 — Security Testing Suite/…/definition.yaml`). The CLI's `yaml-serialize` keeps comments when it rewrites a file. | kept (see Minimal diffs) |

## Example file (`$kind: http-example`)

Key order: `$kind, [id], [name], request, response, order` (confirmed: 740 files `$kind request response order`, 30 with `id`, from `postman-cs/Cust-APOD-Onboarding`).

- `request`: `{url, method, headers?, body?}`, shaped like a request. Maps to `originalRequest`. Confirmed.
- `response`: `{statusCode, statusText, headers (map or list), body: {type, content}}`. Maps to `code`, `status`, `header`, `body`, and `_postman_previewlanguage` (from `body.type`). Confirmed.
- File name: `<sanitised example name>.example.yaml`, with `-1`, `-2` added on collisions. Confirmed (`vihagaashan3-commits/TESTREPO`).

## Environments and globals

| Field | Status | Shape |
|---|---|---|
| `name` | confirmed | string |
| `values[]` | confirmed | `{key, value, enabled}`. Optional: `type` (`default`/`secret`/`text`/`readonly`), `description`, `secret: true` with no `value`. |
| `color` | confirmed (`Fiqqar/Swift_Backend`) | kept, not mapped |
| `$kind: environment` | agent-written only (3 files) | kept if present, never added |
| quoting | confirmed: the app writes every `value` single-quoted (676 `value: ''` against 57 `value: ""`) and does not fold long lines | the writer uses single quotes, always quotes `value`, and does not fold |
| secrets | confirmed: `secret: true`, value omitted (`Jojo-Supawit/SwDevPrac-Hotel-Booking: postman/environments/VacQ.environment.yaml`, `ZER0SEV7N/CafeBackend` globals, `BassemBadr/EShopMicroservices`) | read as `type: secret`, `value: ''`. A secret's value is **never written**, so the caller keeps secret values elsewhere, e.g. in the git-ignored `.apiman/` folder. |
| JSON file under a `.yaml` name | seen once (`soofikoo/tcp_programming` globals) | read as JSON and kept as JSON |

## YAML as Postman writes it

- **Library and settings.** The `yaml` npm package (eemeli) with indent 2, sequences indented under their key, line width 80 and minimum content width 20. Collections use double quotes, except some app versions that use single quotes (`083chandan/workslocal`). Long plain and quoted scalars are folded onto continuation lines. Confirmed by output shape; the CLI bundles yaml 2.8.1 and 2.8.2.
- **Multi-line text.** Written as `|-`, `|`, `|+`, `|2-` (indentation indicator when the text starts with spaces) or `>-`/`>` (lines over 80 characters). A string containing `\r` becomes a folded double-quoted string with escapes. Confirmed: `|-` 10,039 times, `>-` 335, `|2-` 112, `|+` 41, plus 1,774 multi-line double-quoted strings (`bcgov/nr-brmb-ast`).
- **Never seen.** Anchors, aliases, tags, merge keys, multi-document files, tab indentation, and non-empty flow collections. The reader refuses all of these with `file:line`.
- **Seen and handled.** CRLF line endings (373 files), a UTF-8 BOM (7), and no final newline (150). The original line endings and BOM are kept on rewrite.
- **Bugs in the npm library.** Its round trip changes the value for:
  - text whose first line starts with spaces or a tab, when folded
  - a line of one space between newlines, inside double quotes
  - whitespace-only multi-line text

  This writer produces correct YAML in those cases, so it differs from Postman there. Every output is parsed back and compared before it is written.

The writer reproduces 10,562 of 14,281 parseable corpus files byte for byte from the parsed value alone, using the closest of 8 style variants. Files it cannot reproduce are agent-written or come from other Postman versions; they keep their bytes through the rules below.

## Minimal diffs

1. **A file whose parsed value is unchanged is not touched.** Its bytes are never rewritten.
2. **Groups that did not change keep their original value.** A changed file is rebuilt from its parsed original, group by group (url, method, headers, body, auth, scripts, settings, description; request and response for examples). If a group's v2.1 view is unchanged, its original YAML value is kept, including fields this mapping does not model (`$type`, auth `rules`, script `packages`, formdata `contentType`, unknown keys).
3. **Unchanged top-level entries keep their original lines.** The file is rewritten entry by entry: an unchanged top-level entry keeps its original lines and comments. Changed entries are written in the variant (quotes, folding, block style) that best reproduces the existing file.
4. **New files are written in the app's style:**
   - collections: double quotes, folding at 80
   - environments: single quotes, `value` always quoted, no folding

## Names

Rules seen in app-written files, 2,351 name/stem pairs in the corpus:

| Rule | Status |
|---|---|
| Each run of `/ \ : * ? " < >` and `\|` becomes one `-` (`https://x/y` → `https-x-y`) | confirmed (`Hendrich/newman`, `KireseTashaMaharaj/homeIE`, `ZER0SEV7N/CafeBackend`, `Ashfak-Hossain/shortn`) |
| A trailing `.` becomes `-` | confirmed (`postman-cs/Cust-APOD-Onboarding`: `APOD Basic RSS feed-.example.yaml`) |
| Stems are cut to 64 characters | confirmed (`jarrynhallare/se_project_express`, 17 stems of exactly 64) |
| Collisions get `-1`, `-2` | confirmed (`KireseTashaMaharaj/homeIE`: `login as sara-1`) |
| Emoji, non-ASCII, `{{var}}`, `& ( ) [ ] ' , + #` are kept | confirmed |
| Names are unique case-insensitively per directory | CLI doc. No case collisions were seen; the writer enforces it. |
| A trailing space becomes `-` | inferred (Windows cannot store it) |
| Control characters become `-` | inferred |
| Windows reserved names (`CON`, `NUL`, `COM1`…, any case) get `-` appended | inferred, none seen |
| A folder name starting with `.` gets `-` instead | inferred (such folders would be hidden, and are skipped on read; also blocks `..`) |
| An empty name becomes `Untitled` | inferred |

## Ids

App-written requests and folders have **no ids**: the file path is the identity (confirmed). Auth profiles carry UUIDs, referenced by `inherit` (confirmed), and some examples carry `id` (`postman-cs/Cust-APOD-Onboarding`).

- **Reading.** An item takes the file's `id` when there is one. Otherwise it gets `uuid5(NAMESPACE_URL, "postman-v3:" + <collection folder name> + "/" + <relative path of the request file or folder, forward slashes>)`. The collection's `_postman_id` is the same with an empty path. These ids are stable across reads and machines.
- **Writing.** Ids are never written into a file that did not have one. That would add a line to every Postman-written file.
- **Renames.** A rename is detected through the private `_v3.path` and `_v3.name` that `read_collection` puts on every object. The file and its `<name>.resources` folder are moved with `os.replace`, which keeps the inode and lets git see a rename, and rewritten only if their content changes.
- **After a rename.** The derived id changes on the next read, because it follows the path.
- **Without `_v3`.** Objects that lost their `_v3` entry are matched to the existing file with the same sanitised name.

## Order

- **Siblings.** Folders and requests in one directory are sorted together by `order`. Items with no `order` come after, sorted by path. Ties also fall back to the path.
- **Writing.** Existing values are kept when they are still increasing (the longest increasing run). Moved items get a value between their kept neighbours: an integer midpoint when there is room, otherwise a fraction, which the docs allow. New items at the end get the previous value + 1000.
- **Unchanged.** Items whose siblings and sequence did not change keep their values, or keep having none.

## Not verified / gaps

- **Field sets with no real files.** oauth2, digest, awsv4, hawk, ntlm and oauth1 credentials, and request bodies of type `xml`, `html`, `javascript` and `none`. They are passed through key by key; the field names come from fixtures only.
- **`$kind`s not modelled.** `graphql-request`, `grpc-request`, `websocket-request`, `socket.io-request`, `mqtt-request`, `mcp-request` and `llm-request`. These files are left untouched and do not appear in the v2.1 view.
- **No request timeout setting.** No `timeout` setting exists in v3 files, so a v2.1 field for it would be written into `settings` as is.
- **Where `pathVariables` sits.** The position of `pathVariables` against `queryParams` in a new file comes from fewer than 100 files.
- **Folders without a definition.** Whether Postman needs a definition for a folder it did not write is unknown. The module writes one for new folders and never adds one to an existing folder that lacks it.
- **Moves.** Folder and file moves go through temporary names (`.mv-*`) at the collection root. A crash in the middle leaves those hidden entries behind; no data is lost.
- **Windows path length.** Path length on Windows (MAX_PATH) is not checked beyond the 64-character stem limit.

## In ApiMan

`backend/stores.py` serves v3 documents through the same `/api/collections` and `/api/environments` routes as JSON files. The page still gets and puts v2.1 JSON and needs no change.

**Finding them.** The data folder walk that finds JSON documents (8 levels, no hidden folders, no `node_modules`, no symbolic links) also finds v3 collections. A folder is a v3 collection when it has a `.resources/definition.yaml` or `.yml`, holds `*.request.yaml` files of its own, or sits in a `collections` folder and passes `is_collection_dir`. The walk goes top down, so the shallowest such folder is the collection, and nothing inside it is listed on its own. `*.environment.yaml` files are environments. A v3 collection is read again for the listing only when its `fingerprint` changes. A collection that can't be read is still listed, with `error` (for example `Health/Login.request.yaml:3: …`), and getting it answers 400 with that message, prefixed with the collection's id.

**Ids.**

- **Collections.** A v3 collection's id is its folder's path relative to the data folder, with a trailing `/` (`postman/collections/Orders/`). A JSON id always ends in `.json`, so the two can't collide or be confused, and existing ids are unchanged.
- **Environments.** A v3 environment's id is its file path, with the same rules as JSON environments: a bare name means `environments/<name>`.
- **Globals.** `globals.json`, the page's Globals, means `postman/globals/workspace.globals.yaml` (or `globals/workspace.globals.yaml`) when there is no `environments/globals.json`.
- **Items.** An item's id is the file's `id`, or the derived id (see [Ids](#ids)), unless `.apiman/v3-ids.json` has one for that file. After every save the server records there the id the page used for each item whose file doesn't carry it: a new request, or one that moved. So tabs stay attached across reloads, renames and conversions, and no id is ever written into a file.

**Versions and conflicts.** A v3 collection's version (`X-Version`, `If-Match`) is its `fingerprint`, the sizes and modification times of its files, so it is cheap to take and changes when any file does. A YAML environment's version is a hash of its content, as for JSON. A save with a stale `If-Match` answers 409. A file that changes between that check and the write raises `ConflictError` in `write_collection`, which also answers 409.

**`_v3` stays on the server.** `read_collection`'s private entries are not sent to the page. Measured on the fixtures, they more than double the JSON (postair: 522 KB with them, 240 KB without). They also go stale after the page's own first save: the page keeps its copy, so the next save would point at files that were renamed and at hashes that changed. Instead, each `GET` strips `_v3`, and each `PUT`:

1. strips any `_v3` it was sent, so a client can't steer which files are written;
2. reads the folder again;
3. gives each incoming folder, request and example the `path` and `name` of the object with the same id (examples are matched by name within their request), plus the manifest of files just read;
4. writes with `write_collection`, which hydrates the parsed files from disk.

The result is the minimal diff whatever the client kept, after any number of saves from one copy. Objects with unknown ids are new; `write_collection` still matches them to an existing file of the same name in the same folder. A client that sends no ids at all still saves with a minimal diff. Each `PUT` costs about four reads of the folder: 14 ms for a full read of the largest fixture.

**Secrets.** v3 never writes the value of a variable of type `secret`. The server keeps those values in `.apiman/secrets.json` (0600, in the git-ignored private folder), keyed by kind and document id. On a save, every non-empty secret value of an environment, globals or a collection's variables is moved there before the file is written. On a read, it fills the empty value the file has for that key. So a secret keeps working on this computer and is absent for a teammate until they set their own. Clearing the value or removing the variable drops it.

Converting to JSON writes the secret with an empty value and keeps it in `.apiman`. A JSON document that has entries there gets the same treatment. JSON documents that never came from the git layout are unchanged. Exports (`GET /api/export/…`) leave secret values empty. Deleting or converting a document drops its entries.

**Routes.**

| Route | What |
|---|---|
| `POST /api/collections` `{…, "layout": "v3" \| "json"}` | Create. With no `layout`, the `settings.gitLayout` setting decides (default off: JSON). A v3 collection goes to `postman/collections/<Name>/` and a v3 environment to `postman/environments/<Name>.environment.yaml`, unless `folder` is given. |
| `GET` / `PUT /api/settings/git-layout` `{"enabled": bool}` | The setting, stored in `.apiman/state.json` → `settings.gitLayout`. A page save that doesn't carry the key keeps it. |
| `POST /api/convert` `{kind?, id, to?, folder?, force?, version?}` | Converts a JSON collection or environment to the git layout or back (`to` defaults to the other layout). The new document goes next to the original, or in `folder`. Its v2.1 view is compared with the original's, ignoring ids, export metadata and empty lists; when they differ the conversion is undone and refused, naming the first difference, unless `force` is true. The original then moves to `.apiman/backups/<time>-converted-<name>` (the newest 30 backups are kept). Refused while a run is going. Answers `{kind, from, id, layout, backup, items}`, where `items` maps item ids that changed (normally none, because ids are kept). |
| `GET /api/export/{collections\|environments}/<id>` | The document as Postman v2.1 JSON, as a download, without private data or secret values. |
| `DELETE /api/collections/<v3 id>` | Moves the whole folder to `.apiman/backups/<time>-deleted-<name>` rather than deleting files it may not own. |
| `POST /api/import/v3-zip` `{name, data}` | A zipped v3 collection folder (`data` is the zip in base64, at most 36 MB), unpacked into `postman/collections/<Name>/` (`-2`, `-3`… when taken) with the same checks as a Robot project zip (`backend/ziputil.py`): no absolute paths, `..` or links, no `.git`, at most 300 MB and 10,000 files. Refused, and removed again, unless the result reads as a v3 collection. Answers `{id, name}`. |

**In the page.** Settings → Data has the git layout setting. A collection's or environment's ⋯ menu has *Convert to the git layout (YAML)* or *Convert to a JSON file* (asking before a conversion that would change the document), and *Export*, which uses the export route above so secret values stay out. Import accepts a zipped v3 folder.

**Elsewhere in the app.**

- **`server.py run`** takes a v3 folder path, its id or its name, and `*.environment.yaml` files (`backend/headless_run.load_run_doc`).
- **The MCP server** lists and sends v3 requests through the same stores.
- **Live reload** (`instance.data_signature`) also watches `.resources` folders.
- **The git view** lists request files like any other.
- **`gitrepo.init`** writes the `.gitignore` patterns from `postman_v3.GITIGNORE`, the one list.
- **Monitors.** A monitor for a v3 document is refused with an explanation. The CI job runs the pinned ApiMan release (`monitors.APIMAN_TAG`), which predates v3 support. Set `monitors.APIMAN_READS_V3` when the pin moves to a release that has it.
