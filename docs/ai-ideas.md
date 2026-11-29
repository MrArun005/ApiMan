# AI in ApiMan: what others ship, what to build, in what order

Researched on 2026-11-29. Every claim about another product was read on the vendor's own page that day unless it
says otherwise; the URL follows the claim. "Unverified" means I could not confirm it from a primary source.

Contents: [1. Competitors](#1-what-competitors-ship-today) · [2. Ideas](#2-ideas-for-apiman) ·
[3. Any model](#3-any-model) · [4. Any MCP client](#4-any-mcp-client) · [5. Top 10](#5-the-first-ten-to-build)

## 1. What competitors ship today

### Summary

| Product | AI in the app | Cost | Models | Local models | MCP |
|---|---|---|---|---|---|
| **Postman** | Agent Mode (acts on requests, tests, mocks, flows), Agent Mode on Cloud, skills, AI and MCP request types | AI credits: 100 on Free, 400/month on Solo ($9) and per user on Team ($19) | Postman's ("Auto" by default); own OpenAI or Anthropic key on Solo and Team only | No | Own server (remote + local, 100+ tools), MCP client, MCP Generator, plugin for coding agents |
| **Insomnia** (Kong) | Mock servers from a prompt, commit message suggestions | Free "as of v12, though this may change" | Own key: Claude, OpenAI, Gemini, a custom URL | Yes: a `.gguf` file run by the app | MCP client (HTTP and stdio); no server of its own found |
| **Bruno** | Chat assistant, test/doc/script generation as reviewable diffs, autocomplete | Free with own key (beta, v4); org policy on Ultimate | Own key: OpenAI, Anthropic, any OpenAI-compatible endpoint | Yes, through Ollama or vLLM | No in-app client. An "official" server is claimed by third parties: unverified |
| **Hoppscotch** | Rename, body, script and test generation (experimental); AI Assistant that acts (Enterprise only) | Editing features on Cloud and Desktop; Assistant on Enterprise | Assistant: own provider key (Anthropic, OpenAI, …) | Unverified | Own server: stdio, 53 tools, sends requests |
| **Apidog** | Test-case generation, schema edits, compliance and docs checks, field naming, an "AI branch" | "All AI functions are FREE", pay your provider | Own key: OpenAI, Anthropic, Google AI Studio, Vertex, Azure OpenAI, custom | Through the custom provider (unverified in practice) | Own server (reads specs), MCP client, agent debuggers |
| **Thunder Client** | Unverified beyond MCP | MCP reported as paid-plan only by a directory: unverified | n/a | n/a | Own server (`npx thunderclient-mcp`, stdio) |
| **HTTPie** | "HTTPie AI": requests from plain language | Free preview with an account | Vendor's (OpenAI, per its announcement) | No | None found |
| **Yaak** | None, on purpose: "no AI sidebar" | n/a | n/a | n/a | "MCP plugin" and CLI for agents |
| **Kreya** | None found | n/a | n/a | n/a | None found |
| **Requestly** | AI test-case generator from a prompt | Unverified | Unverified | Unverified | Unverified |
| **Kong Konnect** | KAi, an in-product assistant | Part of Konnect | Vendor's | No | Konnect MCP server (same tools as KAi) |
| **Stoplight** | Nothing AI-specific on its site; now under SmartBear | n/a | n/a | n/a | SmartBear's Swagger tooling generates MCP servers (per a competitor's comparison: unverified) |
| **ReadMe** | "Ask AI" on docs, AI writers | Part of plans (unverified which) | Vendor's | No | A hosted MCP server per docs project |
| **Speakeasy** | n/a (generator) | Has a free tier | n/a | n/a | MCP server generated from OpenAPI; an MCP gateway and catalog |
| **Stainless** | n/a (generator) | Reported free and experimental: unverified today | n/a | n/a | MCP server generated beside the TypeScript SDK |
| **Scalar** | n/a | Open-source core | n/a | n/a | "One OpenAPI document in. Docs, MCP, and SDKs out": hosted MCP per API |

### What each actually does

**Postman.**
- Agent Mode is "Postman's AI-powered automation, built into the Postman app": create and manage requests, flows and
  mock servers, debug errors, write and update tests. A cloud variant runs longer tasks against GitHub repositories in
  a sandbox. https://learning.postman.com/docs/use/agent-mode/overview
- The model is "Auto" by default; tools can run automatically or ask first; any MCP server can be added to it by
  editing an `mcpServers` JSON. https://learning.postman.com/docs/use/agent-mode/get-started
- Own key: OpenAI or Anthropic only, and only on Solo and Team plans. "Postman doesn't cap spend on your key."
  https://learning.postman.com/docs/use/agent-mode/use-your-own-api-key
- Credits: 100 (Free), 400 a month (Solo, $9), 400 per user a month (Team, $19 per user), all billed annually.
  https://www.postman.com/pricing/
- Its MCP server has a remote form (`https://mcp.postman.com`, OAuth) and a local one, in three sizes: Minimal, Code,
  and Full (100+ tools). It manages Postman's cloud resources; it needs a Postman account or API key.
  https://github.com/postmanlabs/postman-mcp-server
- The MCP Generator builds an MCP server from public APIs on the Postman API Network; Flows can also be published as
  one. https://learning.postman.com/docs/getting-started/basics/about-ai
- A plugin and `postman init` install skills (`SKILL.md`, `AGENTS.md`) for Claude Code, Codex and Cursor, so the
  user's own coding agent drives Postman through its CLI. Same page.
- Postman also now has "Native Git" projects on the Free plan. ApiMan's git layout is no longer unique to it.

**Insomnia 12.** AI features need an LLM activated in Preferences: Claude, OpenAI, Gemini, a custom URL, or a local
model ("Local LLMs require a `.gguf` file placed in the `/Insomnia/llms/` directory"). Two features use it: mock
servers from a prompt, OpenAPI or a live response, and commit grouping with draft messages. Provider keys "are
stored securely on your local system… and are never synced". Its MCP client speaks HTTP and stdio.
https://developer.konghq.com/insomnia/ai-in-insomnia/ · https://developer.konghq.com/insomnia/mcp-clients-in-insomnia/

**Bruno v4** (announced 2026-08-31). The closest to ApiMan's direction. "Built-in AI assistant but no Bruno-hosted
model." It is off by default; the key is in the OS keychain; "sensitive headers, secret variables, and real response
body values stay on your machine by default"; output "arrives as a proposed diff you review before it lands". The
call goes straight to the provider, not through Bruno. https://blog.usebruno.com/bruno-ai-assistant ·
https://docs.usebruno.com/ai/bruno-ai/introduction (beta; admin policy on Ultimate)

**Hoppscotch.** Editing features are experimental and not in the self-hosted edition. The AI Assistant "can act on
the request, response, environment, and collections", runs requests and manages mocks, with skills from a `/` menu,
on Enterprise only. https://docs.hoppscotch.io/documentation/features/ai-features. Its MCP server runs over stdio
through `npx`, needs Node 22 and a Hoppscotch account, and "sends real HTTP requests".
https://docs.hoppscotch.io/documentation/clients/mcp-server/overview

**Apidog.** AI is off until an admin enables it and adds a provider (OpenAI, Anthropic, Google AI Studio, Google
Vertex, Azure OpenAI, custom). https://docs.apidog.com/enabling-ai-features-1225685m0. "All AI functions are FREE —
you only pay for your chosen AI provider's API usage."
https://docs.apidog.com/overview-of-ai-features-in-apidog-1225682m0. Features in its docs index: test-case
generation, schema modification, endpoint compliance check, documentation completeness check, field naming, an AI
agent debugger, an MCP client, and an MCP server for specs. https://docs.apidog.com/llms.txt

**Yaak** takes the opposite position in its headline: "No cloud platform, no dashboard, no AI sidebar… Built for
agents, without built-in AI", with a CLI and an MCP plugin. https://yaak.app/

**HTTPie AI** creates requests from "human language", "free with an HTTPie account" while in preview, built on
"OpenAI's GPT-3 models" when announced. https://httpie.io/blog/ai. I found no later expansion: unverified.

**Generators.** Speakeasy generates MCP servers from OpenAPI documents and sells a gateway and catalog on top
(https://www.speakeasy.com/docs/standalone-mcp/build-server). Scalar hosts docs, an MCP server and SDKs from one
OpenAPI document (https://scalar.com/). Stainless's generator page did not render for me; third parties describe it
as generated beside the TypeScript SDK (unverified).

### What this means for ApiMan

1. **Bring-your-own-key is the norm outside Postman.** Insomnia, Bruno, Apidog and Hoppscotch all take the user's
   key. "Works with your key" is expected, not a selling point.
2. **Local models are rare and shallow.** Only Insomnia runs one itself, for two features; Bruno reaches Ollama
   through an OpenAI-compatible URL. Nobody shows which features still work on a small local model. That is open.
3. **An assistant that acts is paid or enterprise-only elsewhere**: Postman (credits), Hoppscotch (Enterprise). Bruno's
   assistant proposes diffs; I found no statement that it sends requests itself.
4. **Every competitor's MCP server needs their account or cloud**, except Yaak's plugin and Thunder Client's local
   server. ApiMan's needs neither and already runs from the desktop app.
5. **Nobody found combines** API tests, UI tests with screenshots, run history and git diffs in one local tool. Ideas
   that use those together (failure triage with screenshots, PR text from request-level diffs) have no direct rival.
6. **Postman has already shipped** what ApiMan's roadmap calls differentiators: git-native projects on the free plan,
   an MCP generator, skills for coding agents. Catching up there buys parity, not a lead.

## 2. Ideas for ApiMan

Legend. **Needs**: chat, tools (tool calling), long (long context), vision, json (structured output).
**Small local**: whether a model of roughly 1 to 8 billion parameters does it acceptably. **Effort**: S (days),
M (one to two weeks), L (longer).

| # | Idea | Who, and when | How it works with ApiMan's data | Needs | Small local | What leaves the machine, and how to reduce it | Effort |
|---|---|---|---|---|---|---|---|
| 1 | **Explain this response** | Anyone looking at a 4xx/5xx or a body they don't understand | The open request (method, URL, headers, body) and its response, masked, plus the collection's docs for that request | chat | Yes | Request and response. Mask (already built); send headers by name only unless asked; cap the body | S |
| 2 | **Write tests from this response** | After a request works, before saving | The response body and status become `pm.test` assertions (status, schema shape, key fields), shown as a diff against the existing test script | chat, json | Mostly: shape assertions yes, business rules no | The response. Send a type skeleton (keys and types) in place of values by default | S |
| 3 | **Fix this failing test** | A collection or Robot run just failed | The failed assertion, its script, the response it ran against, and the last passing run's response from history; proposes a script change or says "the API changed, not the test" | chat, long | Partly | Two responses and a script. Diff the two locally and send only the differing parts | M |
| 4 | **Build a request from words, cURL, a log line or HAR** | Starting from documentation, a colleague's message, a browser export | Parse cURL and HAR locally (no model). The model handles prose and messy logs, and maps onto existing variables (`{{base}}`) and auth | chat, json | Yes for cURL-like text; prose needs a mid-size model | The pasted text, which may hold a token: mask before sending, and say so | S |
| 5 | **Assistant that acts** | Exploring an API, reproducing a bug, "send these five and compare" | The MCP tools ApiMan already has (list, send, run, read runs) as the model's tools, inside the app, with a confirmation before anything that isn't read-only | tools, long | Poorly: small models pick the wrong tool or send wrong argument shapes | Whatever the tools return, masked twice (MCP and AI layers). Read-only by default; per-tool approval | M |
| 6 | **Tests from OpenAPI** | Importing a spec with no tests | For each operation: a happy path, required-field and type violations, auth missing. Uses the spec's schemas, so most cases are generated by code and the model only names them and picks realistic values | json, long | Yes, with code doing the enumeration | The spec, usually not secret. Nothing from responses | M |
| 7 | **Schema inference and contract drift** | A monitor or run starts failing after a backend change | Infer a JSON shape per request from history (code, no model); compare new responses; the model writes one sentence per change ("`price` became a string in 3 of 40 responses") | chat | Yes | Field names and types only, no values | M |
| 8 | **Test-data generation** | Filling a data file for a data-driven run | From the request's body and variables, produce CSV or JSON rows: valid, boundary, invalid, with an `expectedStatus` column ApiMan already understands | json | Yes | Field names and one example row; replace values with their types | S |
| 9 | **Auth troubleshooting** | A 401/403 that "should work" | Rules first: token expired (decode the JWT locally), wrong audience, missing scope in `WWW-Authenticate`, clock skew, auth inherited from the wrong folder. The model explains what the rules found and suggests the next check | chat | Yes | Header names, decoded token claims without the signature, the error body. Never the token | S |
| 10 | **Security review of a collection** | Before sharing or committing a collection | Code finds the facts: secrets in plain variables, tokens in URLs, `http://` with credentials, disabled TLS checks, scripts calling other hosts. The model ranks them and writes the fix | chat | Yes | Finding descriptions, not the secret values | S |
| 11 | **PR description from request-level git diffs** | Opening a pull request for collection changes | The v3 layout has one file per request, so the diff is already per request: "3 requests added, `Create order` body gained `currency`, auth moved to the folder" | chat | Yes | The diff, masked. Secrets are already kept out of v3 files | S |
| 12 | **Monitor failure triage** | A scheduled run in CI went red overnight | The run's results (read from the user's CI as today), the previous green run, and recent commits to the collection: "started failing after commit abc; same assertion in 4 requests; the staging base URL returns 503" | chat, long | Partly | Results and commit messages. Send the differences between the two runs | M |
| 13 | **Robot test triage with screenshots** | A UI test fails | The failure message, the keyword steps, the API calls ApiMan recorded during the test, and the screenshot at the failure. The model says what the screen shows against what the step expected | vision, long | No: needs a vision model | A screenshot of the user's app, which may show personal data. Ask each time; offer text-only triage | M |
| 14 | **Self-healing locators** | A selector broke after a UI change | From the failing step, the DOM snapshot around it and the screenshot, propose a replacement locator as a diff to the `.robot` file; rerun that one test to prove it | vision, tools | No | DOM and screenshot. Send the DOM subtree only | L |
| 15 | **Write Robot UI tests** | Automating a flow someone can describe | The live browser view already exists: the model proposes steps, ApiMan runs them, the model sees the screen and continues. Output is a `.robot` file | vision, tools, long | No | Screens of the app under test | L |
| 16 | **Docs for a collection** | Publishing the static docs ApiMan already generates | Per request: a description, parameter meanings, an example taken from a saved response. Only fills what is empty; shown as a diff | chat | Yes | Request shapes and example bodies, masked | S |
| 17 | **Mocks from a description or spec** | Front end needs an API that doesn't exist yet | ApiMan's mocks serve saved examples, so this generates example responses per request (several statuses), from a spec or a sentence | json | Yes | The spec or description only | S |
| 18 | **Search history in plain words** | "the request that returned 500 last Tuesday" | Translate the question to a filter over run history and request history (date, status, URL, text), run locally, show the rows. The model never sees the history itself | json | Yes | The question only | S |
| 19 | **MCP generator: collection → MCP tools** | Giving a team's API to their AI apps | Each saved request becomes a tool (name, description, input schema from its variables and body); ApiMan serves them through its existing MCP server with the same masking and extra-variable rules. No model is needed to build it; a model can write the descriptions | none (chat optional) | Yes | Nothing at build time. At run time, what the AI app asks for | M |
| 20 | **Agent mode: a goal, end to end** | "Check the order flow works on staging and tell me what's broken" | Idea 5 plus planning, a step and token budget, a written report at the end, and a run record in History | tools, long | No | Everything the tools return over many turns. Budget, read-only mode, per-environment allow-list | L |
| 21 | **Commit message and change grouping** | Committing in the Changes screen | The staged diff per request, grouped into suggested commits. Insomnia ships this | chat | Yes | The diff, masked | S |
| 22 | **"What changed?" between two responses or runs** | Comparing staging and production, or today and yesterday | The structural diff is code (ApiMan has a diff view); the model summarises it in one paragraph | chat | Yes | Changed paths and types; values only on request | S |
| 23 | **Name things** | Saving a request called "New request" | Suggest a name and folder from the method, URL and body. Hoppscotch ships this | chat | Yes | Method and URL path | S |
| 24 | **Local-model capability check** | Choosing a model in Settings | One click runs three probes against the chosen model (plain answer, JSON answer, one tool call) and marks which features will work | none | n/a | A fixed test prompt | S |

Ideas 24 and 19 came out of the research and the provider work, not the brief: nobody found tells the user what a
local model can and can't do, and ApiMan's MCP server already has the safety rules a generated tool needs.

**Skeptical notes**

- **5 and 20 are where trust is lost.** A model that sends a `DELETE` to production once is remembered. Default to
  read-only tools, show every call before it runs unless the user turned that off for an environment, and never let
  the model choose the environment.
- **13 to 15 depend on vision models** and on sending screenshots of someone's application. They are the most
  distinctive ideas and the hardest to make private. Offer them only with an explicit per-use consent.
- **2, 6 and 8 produce plausible nonsense** when the model invents business rules. Keep generated assertions to what
  the response or spec proves (status, shape, required fields) and mark anything else as a suggestion.
- **Most "S" ideas are one prompt and a diff view.** The work is the review surface (a diff the user accepts), which
  the UI session must build once and reuse.
- **7, 10, 18 and 19 need little or no model.** Building the non-AI part first gives a feature that works offline,
  with AI as a summary on top.

## 3. Any model

**The capability floor** (what can be assumed of whatever the user connects)

| Capability | Frontier hosted (Claude, GPT, Gemini) | Mid-size local (around 14B to 32B) | Small local (1B to 8B) |
|---|---|---|---|
| Plain chat, explanation | Yes | Yes | Yes, shorter and less exact |
| JSON that parses | Yes, with schema enforcement | Usually | Often; must be validated and retried |
| Tool calling: right tool | Yes | Usually | Unreliable |
| Tool calling: right argument shape | Yes | Usually | Unreliable |
| Parallel tool calls | Yes | Sometimes | Rarely |
| Long context (a whole collection, a long run) | 1M tokens on current models | 32K to 128K nominal, quality falls well before the limit | 4K to 32K |
| Vision | Yes | Some models | Few |

Evidence from this project, not the literature: in the provider session a 1.5B model (`qwen2.5:1.5b` on Ollama, 32K
context) answered a tool-calling request with the right tool and the argument `{"request": {"type": "Get user"}}`
where the schema asked for a string. It did use the tool result correctly on the next turn. One model, one run:
enough to show the failure mode, not to measure it. The rows for mid-size models are my expectation from general
experience and are unverified here.

**How competitors handle keys** (from section 1): Postman sells credits and allows an OpenAI or Anthropic key on paid
plans; Insomnia, Bruno, Apidog and Hoppscotch's assistant take the user's key and don't resell model access; only
Insomnia runs a local model itself. Nobody found offers a free hosted model with no account.

**Recommended defaults per task**

| Task | Default | Why |
|---|---|---|
| Explain, name, commit message, summarise a diff | The user's cheapest configured model; a local one if present | Short input, low stakes, runs constantly |
| Tests, test data, docs, mocks | The user's default model, with JSON output validated | Needs to follow a format; errors are visible in a diff |
| Assistant and agent mode | The strongest configured model; refuse to start on a model that failed the tool probe | Tool errors compound over turns |
| Screenshot triage, UI test writing | A vision-capable hosted model, chosen explicitly | No small local model does this well |

`backend/ai` already has per-task provider and model settings (`tasks`), so these are defaults to ship, not code.

**Fallback when a model has no tool support**

1. Detect it: the provider says so (`tools_unsupported` is already a normalized error), the user marked it, or the
   probe in idea 24 failed.
2. For single-step features (ideas 1 to 4, 8, 16, 17, 21 to 23): don't use tools at all. Put the data in the prompt and
   ask for JSON; validate; retry once with the validation error. These features should be written this way for every
   model, so they don't depend on tool calling.
3. For the assistant: offer a "guided" mode in which the model proposes one next action as JSON, ApiMan shows it and
   the user clicks to run it. Slower, and it works on almost any model.
4. Say what is degraded ("This model can't call tools: the assistant will suggest steps for you to run") instead of
   hiding the feature or failing mid-conversation.
5. Always validate tool arguments against the tool's schema before running anything, whatever the model. The
   provider layer parses arguments; it does not check them.

## 4. Any MCP client

Checked against each app's documentation on 2026-11-29 while building ApiMan's installers; `docs/mcp.md` on the
`mcp-core` branch has the config paths.

| App | Transports | One-click mechanism | Source |
|---|---|---|---|
| Claude Desktop | stdio from its config file; remote servers through Connectors | Extension bundles (`.mcpb`: a zip with `manifest.json`); a local server can't be added by link | https://modelcontextprotocol.io/docs/develop/connect-local-servers · https://github.com/modelcontextprotocol/mcpb |
| Claude Code | stdio, HTTP (`streamable-http` accepted as an alias), SSE | `claude mcp add` / `claude mcp add-json`; plugins | https://code.claude.com/docs/en/mcp |
| Cursor | stdio, HTTP, SSE | `cursor://anysphere.cursor-deeplink/mcp/install?name=…&config=<base64 JSON>` | https://cursor.com/docs/context/mcp/install-links |
| VS Code (GitHub Copilot) | stdio, HTTP, SSE (legacy) | A guided "MCP: Add Server"; the old `vscode:mcp/install` link is no longer in the docs | https://code.visualstudio.com/docs/copilot/reference/mcp-configuration |
| Windsurf / Devin Desktop | stdio, HTTP, SSE | None documented; a config file | https://docs.devin.ai/windsurf/plugins/cascade/mcp |
| Zed | stdio, HTTP | Extensions for listed servers; settings for custom ones | https://zed.dev/docs/ai/mcp |
| Gemini CLI | stdio, HTTP (`httpUrl`), SSE (`url`) | `gemini mcp add` | https://github.com/google-gemini/gemini-cli/blob/main/docs/tools/mcp-server.md |
| OpenAI Codex CLI | stdio, HTTP | `codex mcp add` | https://developers.openai.com/codex/mcp |
| LM Studio | stdio, HTTP | `lmstudio://add_mcp?name=…&config=<base64 JSON>` | https://lmstudio.ai/docs/app/mcp/deeplink |
| Cline | stdio, Streamable HTTP | None; its settings JSON or UI | https://docs.cline.bot/mcp/configuring-mcp-servers |
| ChatGPT | Remote only: OpenAI's servers call the MCP server over the internet | Added as a connector or plugin by URL | https://platform.openai.com/docs/mcp |
| Postman, Insomnia, Apidog | MCP clients inside API tools (HTTP and stdio) | Config JSON | section 1 |

What follows for ApiMan:

- **stdio covers every desktop app** in the table and needs nothing running. It is the right default, and what the
  installers write.
- **HTTP on localhost** works for Claude Code, Cursor, VS Code, Zed, Gemini CLI, Codex, LM Studio and Cline with a
  static bearer header. It does not work for ChatGPT or for Claude's web connectors, which call from the vendor's
  servers and need a public HTTPS address.
- **Reaching ChatGPT would mean exposing ApiMan to the internet** through a tunnel. ApiMan can send requests into
  the user's network, so that is a security decision to make deliberately, with OAuth, not a setup convenience. My
  recommendation is not to build it.
- **The protocol itself moved in July 2026.** Revision 2026-07-28 removed the `initialize` handshake and sessions.
  ApiMan's server speaks both that and the older revisions, verified against the official Python SDK 2.3.0 (new
  protocol) and TypeScript SDK 1.32.2 (older ones). Which revision each app in the table uses today is unverified.

## 5. The first ten to build

Ranked by value to an ApiMan user now, against effort and risk. All of them run on the provider layer and MCP
server that already exist on the `ai-providers` and `mcp-core` branches.

| Rank | Idea | Effort | Why here |
|---|---|---|---|
| 1 | **Explain this response** (1) | S | The moment everyone hits daily. One prompt, works on a small local model, low risk. It also forces the two shared pieces every later feature needs: the "data leaves this computer" notice and the answer panel. |
| 2 | **Write tests from this response** (2) | S | The most-asked-for AI feature in API clients (Postman, Bruno, Hoppscotch, Apidog, Requestly all have it). Forces the reviewable-diff surface, reused by 3, 6, 16 and 21. |
| 3 | **Build a request from cURL, logs or words** (4) | S | Removes the blank-page start. Half of it needs no model, so it is useful with AI off. |
| 4 | **Local-model capability check** (24) | S | Cheap, and nobody else has it. It makes "any model" honest: users see what their model can do before a feature fails on them. |
| 5 | **Assistant that acts, read-only first** (5) | M | ApiMan's own MCP tools become the assistant's tools. Elsewhere this is paid (Postman) or enterprise-only (Hoppscotch). Ship list, read and send-with-confirmation; leave autonomy for later. |
| 6 | **Fix this failing test** (3) | M | Uses run history, which most competitors don't keep locally. Turns a red run into a proposed change or a clear "the API changed". |
| 7 | **PR description and commit messages from request-level diffs** (11, 21) | S | Only possible because of the one-file-per-request layout. Small, visible in every team workflow. |
| 8 | **Robot failure triage with screenshots** (13) | M | The one idea no API client can copy without a UI test runner. Needs a vision model and explicit consent; text-only triage ships first. |
| 9 | **Contract drift from history** (7) | M | Mostly code, works offline, and gives monitors a reason to be read. The model adds a sentence per change. |
| 10 | **MCP generator: collection → MCP tools** (19) | M | Parity with Postman's generator, with a difference that matters: the tools run locally under ApiMan's masking and destination rules, with no account. |

**Left out of the first ten, deliberately:** agent mode end to end (20) until the read-only assistant has earned
trust; self-healing locators and UI test writing (14, 15), which are large and depend on vision models; docs and mock
generation (16, 17), which are easy to add once the diff surface exists; and anything that exposes ApiMan to the
internet for ChatGPT.

**One sequencing constraint:** ranks 1 to 3 share three pieces that should be built once: the consent notice, a
streaming answer panel, and a diff-and-accept view. If those are built as part of rank 1 and 2, ranks 3, 6 and 7 are
mostly prompts.
