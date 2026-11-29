# AI in ApiMan: the server side

`backend/ai/` lets ApiMan's AI features use whatever model the user has: Anthropic Claude, OpenAI, Google Gemini,
Azure OpenAI, a local Ollama or LM Studio, OpenRouter, Groq, Mistral, or any OpenAI-compatible endpoint. It is the
server half only: the screens, and the loop that lets a model call tools, are built on top of it. Python standard
library only; no provider SDK.

Contents: [Providers](#providers) · [Models](#models) · [Keys](#keys) · [Outbound safety](#outbound-safety) ·
[What leaves this computer](#what-leaves-this-computer) · [Routes](#routes) · [The chat interface](#the-chat-interface) ·
[The tool loop](#the-tool-loop) · [Errors](#errors) · [For the screens](#for-the-screens) · [How it was checked](#how-it-was-checked) ·
[Open questions](#open-questions)

## Providers

Three wire formats cover every provider (`backend/ai/providers/`). Docs were checked on 2026-11-29.

| Kind (`kind`) | Format | Address | Key (also from) | Verified |
|---|---|---|---|---|
| `anthropic` | Anthropic Messages, `POST /v1/messages`, `anthropic-version: 2026-10-21` | `https://api.anthropic.com` (fixed) | `x-api-key` (`ANTHROPIC_API_KEY`) | fixtures from the docs |
| `openai` | OpenAI Responses, `POST /v1/responses` (or Chat Completions: `wire: "chat"`) | `https://api.openai.com/v1` (fixed) | `Authorization: Bearer` (`OPENAI_API_KEY`) | fixtures from the docs |
| `gemini` | Chat Completions on Gemini's OpenAI endpoint | `https://generativelanguage.googleapis.com/v1beta/openai` (fixed) | `Authorization: Bearer` (`GEMINI_API_KEY`, `GOOGLE_API_KEY`) | fixtures (request shape) |
| `azure` | Responses at `<base>/openai/v1/responses` (or Chat Completions; or the dated route `<base>/openai/deployments/<deployment>/chat/completions?api-version=…`) | the user's `https://RESOURCE.openai.azure.com` | `api-key` (`AZURE_OPENAI_API_KEY`) | fixtures (request shape) |
| `ollama` | Chat Completions at `/v1` | `http://127.0.0.1:11434/v1` by default | none | **live**: Ollama with `qwen2.5:1.5b` |
| `lmstudio` | Chat Completions at `/v1` | `http://127.0.0.1:1234/v1` by default | none | fixtures |
| `openrouter` | Chat Completions | `https://openrouter.ai/api/v1` (fixed) | Bearer (`OPENROUTER_API_KEY`) | fixtures (request shape) |
| `groq` | Chat Completions | `https://api.groq.com/openai/v1` (fixed) | Bearer (`GROQ_API_KEY`) | fixtures (request shape) |
| `mistral` | Chat Completions | `https://api.mistral.ai/v1` (fixed) | Bearer (`MISTRAL_API_KEY`) | fixtures (request shape) |
| `compatible` | Chat Completions (or Responses) | the user's base URL (vLLM, LiteLLM, a gateway) | optional Bearer | fixtures |

"Fixtures from the docs" means a fake server answers with the response and stream shapes copied from the provider's
documentation. No cloud provider was called live: no API key was set in the session.

**Anthropic.** Follows the Claude API reference (through the `claude-api` skill): `system` top-level, tools as
`{name, description, input_schema}`, tool results as `tool_result` blocks with every result of one turn in a single
user message. Streaming with tools sets `eager_input_streaming`, so large arguments arrive as written and are parsed
and checked here. Prompt caching: the system prompt and the tool list carry `cache_control` (the stable prefix), and
top-level `cache_control` caches the conversation up to its last block, so a tool loop pays for its history once
(`usage.cacheRead` shows it). The assistant turn is replayed exactly as received, because thinking blocks carry
signatures the API checks. API version 2026-10-21 rejects `temperature`, so it is left out with a notice. Thinking
is left at the model's default. On the models that have it, a declined request (`stop: "refusal"`) is re-run on a
fallback model in the same call (`fallbacks: "default"`); `refusalFallback: false` in a request turns that off.

**OpenAI: why the Responses API as well.** OpenAI's model pages say to use the Responses API for function calling,
and that Chat Completions takes tools only with reasoning set to `none`, which the current flagship models reject.
An assistant that calls tools on OpenAI's own models therefore needs Responses. It is used statelessly
(`store: false`): the whole conversation is sent each time, and an answer's output items (reasoning items with their
encrypted content, function calls) are replayed as received. Chat Completions stays for everything compatible with
it, and can be chosen for `openai` and `azure` with `wire: "chat"`.

**Gemini: the OpenAI-compatible endpoint, not the native API.** Google's docs confirm streaming, function calling and
the model list on that endpoint. Its native API is in the middle of a change (the current guides describe a new
Interactions API in place of `generateContent`), so the stable, documented surface was chosen. Fields Gemini adds to
a tool call (its thought signature travels in `extra_content`) are kept and sent back with the call. Not live-tested.

**Models without tool support.** A provider can be marked `tools: false` in the settings. A request with tools to
such a provider, or to a model that answers "does not support tools", fails with `tools_unsupported` and a message
that says to choose another model. A caller that can work without tools sends `toolsOptional: true`: the request
then goes without them and a `tools_dropped` notice says so. Nothing is dropped silently.

## Models

`GET /api/ai/models?provider=<id>` asks the provider: Anthropic `GET /v1/models` (paged), OpenAI and compatible
servers `GET <base>/models`, Ollama `GET /api/tags` (which also gives each model's context size), Azure
`GET <base>/openai/v1/models`. The answer marks ApiMan's suggestions and puts them first. When the provider can't
be asked (no key yet, it is down), the suggestions alone come back with the reason. Any other model id can be typed:
the settings accept any id, so the built-in list is never the only choice.

Defaults shipped (each provider's own "start here" model on 2026-11-29, replaceable per provider and per task):

| Provider | Default | Also suggested | Source |
|---|---|---|---|
| Anthropic | `claude-opus-5-5` | `claude-sonnet-5-5`, `claude-haiku-5-5`, `claude-fable-5-2` | the `claude-api` skill's model table |
| OpenAI | `gpt-6.2-sol` | `gpt-6.2-astra`, `gpt-6.1-terra`, `gpt-6-luna` | https://platform.openai.com/docs/models |
| Gemini | `gemini-4-hydrogen` | `gemini-4-neon`, `gemini-4-carbon`, `gemini-4-argon` | https://ai.google.dev/gemini-api/docs/models |
| Groq | `openai/gpt-oss-120b` | `openai/gpt-oss-20b`, `llama-3.3-70b-versatile` | https://console.groq.com/docs/models |
| OpenRouter | `openrouter/auto` | | https://openrouter.ai/docs |
| Mistral | `mistral-large-latest` | | not re-verified: Mistral's model page didn't load in the session |
| Azure, Ollama, LM Studio, compatible | none: the user's deployment or installed model | | |

## Keys

- A key is kept only in the operating system's credential store, under "ApiMan AI" and the provider's id: the macOS
  Keychain (through `security`, the key passed on its input as hex), Windows Credential Manager (the `Cred*` API), or
  the Secret Service on Linux (`secret-tool`, which reads the secret from its input).
- **Why not git's credential helper**, which holds GitHub and GitLab sign-ins: it stores one sign-in per web host, so
  two providers on one host can't each have a key; it needs git installed and a helper configured, which a desktop
  user of AI features may not have; and it would put AI keys among git's own credentials, where git offers them to
  anything that asks for that host.
- A key is never written to a file of ApiMan's or the data folder, never put on a command line, never sent to the
  page, and never logged. The page learns only `hasKey` and `keySource` (`"keychain"` or `"environment"`).
- The environment is read too (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`…). A stored key wins.
- Local providers need no key. A `compatible` endpoint's key is optional.
- Where there is no store (a Linux machine without a keyring), saving a key answers 409 `no_key_store` with what to
  do instead (set the environment variable). There is no plain-file fallback.
- A provider whose address changes, or that is removed, loses its stored key: the key was for the old server.

## Outbound safety

`backend/ai/outbound.py` makes every request.

- **Where a request may go.** Hosted providers have a fixed address in the code. Other providers have a base URL
  that lives in the settings and changes only through `PUT /api/ai/settings`. It must be `https://`; plain `http://`
  is accepted only for this computer (`localhost`, `127.0.0.0/8`, `::1`), so a local Ollama works and a key can't be
  sent in the clear to another machine. A request to any other origin is refused before it is sent.
- **Settings live outside the data folder** (`~/.apiman-ai.json`, owner-only). Nothing in a collection, an
  environment, or a cloned or imported folder can add a provider or move one. A test plants look-alike settings
  files and fields in the data folder and checks nothing changes.
- **No redirect is followed.** A provider that answers with one gets `redirect_refused`; the other server never
  hears from ApiMan.
- **TLS and the network** are the user's: `config.tls_context()`, `--ca-file`, and the data folder's network
  settings (extra CA file, proxy, client certificates) apply as they do to the user's own requests.
- **Caps.** A whole answer: 8 MB. A stream: 64 MB and 15 minutes, with 120 s allowed between bytes (300 s for a
  local model, which may still be loading). At most 8 chats at once.
- **Scrubbing.** The key, and anything shaped like a credential, is removed from every error text. As a last net,
  the key is replaced in every event before it leaves `chat.run`, whatever the provider sent back.

## What leaves this computer

Nothing leaves until the user sets up a provider and something calls `POST /api/ai/chat`. Each call names a
`feature`; a feature that is off in the settings sends nothing (`feature_off`).

| Feature (`feature`) | Sent to the chosen provider |
|---|---|
| `assistant` | The user's messages, and what the assistant's tools returned: request names, URLs, response bodies, run results. |
| `explain` | The request (method, URL, headers, body) and the response it got. |
| `tests` | The request, a sample response, and the test code already there. |
| `build` | The user's description, and the names of the collection's requests and variables. |

Always, for every feature:

- **Masked first** (on by default, `maskSecrets`): the system prompt, the user's text and tool results pass through
  `masking.text_masker`. It replaces every saved secret value of the data folder (Secret-type variables, variables
  with secret-looking names, credentials in a collection's auth) and their URL-encoded and JSON-escaped forms,
  credentials in header-like text (`Authorization: Bearer …`, `Cookie: …`), `user:password@` in URLs, and the
  password, token and key fields of JSON. An assistant turn being replayed is the provider's own text and is not
  rewritten.
- **Not sent:** the API key (it travels only in the request's header to that provider), the data folder's files
  beyond what the feature put in its messages, ApiMan's session token, other providers' keys.
- **To whom:** only the provider chosen for that request. With a local provider (Ollama, LM Studio) nothing leaves
  the computer. With OpenRouter or a gateway, the text goes to it and on to the model it routes to.
- **Kept there?** That is the provider's policy, not ApiMan's. Requests to OpenAI's Responses API are sent with
  `store: false`.
- Masking hides known secrets and common shapes. It cannot know that an ordinary-looking value in a response body
  is confidential. The notice on the screens should say so.

## Routes

All need the page's session token, like every `/api` route. Errors are `{"error": "…"}` with 400 unless noted.

| Route | Body | Answer |
|---|---|---|
| `GET /api/ai/settings` | | `{settings, kinds, features, tasks, keyStore}` |
| `PUT /api/ai/settings` | any of `providers`, `tasks`, `features`, `maskSecrets` (each replaces the stored one) | the same as GET |
| `GET /api/ai/providers` (`?check=1` also calls hosted providers) | | `{providers: [{id, kind, name, model, wire, local, baseUrl?, needsKey, hasKey, keySource, configured, reachable, error?}]}` |
| `POST /api/ai/providers/<id>/key` | `{"key": "…"}` | `{id, hasKey, keySource}`; 409 `no_key_store` when the system has no store |
| `DELETE /api/ai/providers/<id>/key` | | `{id, hasKey, keySource}` |
| `POST /api/ai/providers/<id>/test` | `{}` or `{"model": "…"}` | `{ok: true, ms, model, reply, usage}` or `{ok: false, ms, error: {code, message}}`: one tiny request |
| `GET /api/ai/models?provider=<id>` | | `{provider, source: "live" \| "defaults", default, models: [{id, name, context?, suggested?, unlisted?}], error?}` |
| `POST /api/ai/chat` | see below | see below |
| `POST /api/ai/chat/<id>/cancel` | `{}` | `{cancelled: true \| false}` |

`settings`: `{providers: [{id, kind, name, baseUrl?, wire, model, tools?, apiVersion?, deployment?}], tasks: {default?, assistant?, explain?, tests?, build?: {provider, model}}, features: {assistant, explain, tests, build: bool}, maskSecrets: bool}`.
`reachable` is checked for local providers on every call (it costs nothing and tells the screen whether Ollama is
running) and is `null` for hosted ones unless `?check=1`.

## The chat interface

`POST /api/ai/chat` makes **one** model call.

```json
{"feature": "assistant", "provider": "anthropic", "model": "claude-opus-5-5",
 "system": "You are ApiMan's assistant…",
 "messages": [{"role": "user", "content": "Why does Get user return 401?"}],
 "tools": [{"name": "send_request", "description": "…", "parameters": {"type": "object", "properties": {…}}}],
 "maxTokens": 8000, "temperature": 0.2, "effort": "low", "toolsOptional": false, "stream": true}
```

Only `messages` is required. `provider` and `model` default to the feature's task, then the `default` task, then the
first provider and its model.

**Messages** (oldest first):

| Role | Fields |
|---|---|
| `user` | `content`: text, or parts `[{"type": "text", "text"}, {"type": "image", "mediaType", "data": base64}]` |
| `assistant` | `content`: text; `toolCalls`: `[{"id", "name", "arguments": {…}}]`; `raw`: the turn as its provider sent it |
| `tool` | `toolCallId`, `name`, `content`: text (JSON as text), `isError` |

**Three ways to get the answer**

1. Default: `{"id", "stream"}`. The events are then read like any streaming response in ApiMan:
   `GET /api/stream/<id>?from=n` returns `{chunks, next, done}`, where the chunks are server-sent-event text
   (`event: text\ndata: {…}\n\n`). This reuses `backend/streams.py`, so the page needs no second streaming path.
2. With `Accept: text/event-stream`: the same events straight down the response. Closing the connection cancels.
3. With `"stream": false`: one JSON answer `{provider, model, message, stop, usage, notices}` or `{error}`.

**Events**, in order:

| Event | Fields | Meaning |
|---|---|---|
| `start` | `id`, `provider`, `model` | the call is under way; `id` cancels it |
| `notice` | `code`, `message` | something was changed or left out: `temperature_ignored`, `tools_dropped`, `waiting` (with `seconds`) |
| `text` | `text` | a piece of the answer |
| `thinking` | `text` | a piece of the model's reasoning summary, where the provider gives one |
| `tool_call_start` | `index`, `id`, `name` | a tool call begins |
| `tool_call_delta` | `index`, `arguments` | a piece of the arguments' JSON text |
| `tool_call_end` | `index`, `id`, `name`, `arguments` (object or `null`), `error?` | the call is complete; `error` says why the JSON didn't parse |
| `usage` | `input`, `output`, `cacheRead`, `cacheWrite` | tokens |
| `stop` | `reason`, `message` | the end. `reason`: `end`, `tool_calls`, `max_tokens`, `refusal`, `content_filter`, `cancelled` |
| `error` | `code`, `message`, `status?`, `retryAfter?` | the end, instead of `stop` |

Parallel tool calls are separate `index` values in one answer. `message` in `stop` is the assistant turn, ready to
append to `messages`.

## The tool loop

The loop belongs to the next session; `chat` is built so it stays small:

```text
messages = [user message]
repeat:
    events = POST /api/ai/chat {feature, system, messages, tools}
    stop = the stop event            (an error event ends the loop with its message)
    messages.append(stop.message)    # as it is, raw included
    if stop.reason != "tool_calls": done
    for call in stop.message.toolCalls:        # run them together when there are several
        if call.error: result = {isError: true, content: call.error}      # the model sent broken JSON: tell it
        else: validate call.arguments against the tool's schema, ask the user where the tool changes something, run it
        messages.append({role: "tool", toolCallId: call.id, name: call.name, content: result as text, isError})
```

Rules the loop must keep:

- **Pass `stop.message` back untouched.** Its `raw` field is the provider's own form of the turn (thinking blocks
  with signatures, encrypted reasoning items, a tool call's extra fields). It is replayed only to the provider and
  wire that produced it; switching provider mid-conversation works, rebuilt from the normalized fields.
- **Answer every tool call** of a turn before the next request, each with its `toolCallId`. The server puts them
  into the provider's shape (Anthropic: one user message holding every result).
- **Validate arguments.** `arguments` is parsed JSON, not checked against the tool's schema. Small local models send
  the wrong shape often: in the live Ollama run the 1.5B model sent `{"request": {"type": "Get user"}}` for a string
  parameter. Return such a call to the model as an error result; don't run it.
- **`max_tokens` with tool calls** means a call may be cut off: don't run calls from that turn.
- **`refusal` and `content_filter`** end the loop; show `message.content` if there is any.
- **Cap the loop** (turns, total tokens from `usage`) and keep the user able to stop it (`/cancel`).
- The same tools the MCP server offers are the natural tool set; their results are already masked there, and are
  masked again here before they leave.

## Errors

| `code` | When | The message says |
|---|---|---|
| `no_key` | the provider needs a key and has none | add one in Settings → AI |
| `auth` | 401, 403 | the key is wrong, expired or not allowed |
| `rate_limited` | 429 | try again in N s (`retryAfter`). Up to 20 s is waited out here, twice at most, with a `waiting` notice |
| `quota` | 429 for spending or credit | the account is out of credit |
| `context_too_long` | the conversation exceeds the model's window | start a new one, or remove earlier messages or large responses |
| `tools_unsupported` | the model can't call tools | choose a model that can |
| `not_found` | 404 | the model id or the base URL is wrong |
| `bad_request` | 400, 422, or a request ApiMan refused before sending | what was wrong |
| `overloaded`, `provider_error` | 5xx, 529, an error inside a stream | try again in a moment |
| `redirect_refused`, `refused` | a redirect, or an address that isn't the provider's | nothing was sent there |
| `unreachable`, `network`, `timeout` | nothing answering (a local server not running), or the connection failed | is it running? |
| `too_large`, `bad_answer` | past the size cap, or not JSON | check the base URL |
| `feature_off` | the feature is switched off | it is off in Settings → AI |
| `internal` | a bug in ApiMan | the exception's name |

## For the screens

**Provider and key settings** (Settings → AI)

- A list of providers from `GET /api/ai/providers`, and "Add provider" from `kinds` in `GET /api/ai/settings`.
- Per provider: name, kind, base URL (only where `needsBaseUrl` or a `defaultBaseUrl` exists), the request format
  where `wires` has two, the default model, "This model can't use tools".
- Key field states: no key ("Add a key"), key from the environment ("Using ANTHROPIC_API_KEY from the environment";
  no remove button), key stored ("Kept in the macOS Keychain", with Replace and Remove). The field is write-only:
  never show a stored key, there is nothing to show.
- `keyStore.available: false`: show its `message` in place of the key field.
- "Test": `POST …/test`. Show "Works: replied in 840 ms" or the error's message.
- Local providers: `reachable: false` → "Ollama isn't running on this computer" with its base URL.
- Changing a base URL: warn "The saved key will be removed: it was for the old address."

**Model picker**

- `GET /api/ai/models?provider=`. Suggested models first, then the rest; always a free-text field for another id.
- `source: "defaults"`: show the suggestions and the reason (`error.message`) as a hint, not as a failure.
- Per-task defaults: Assistant, Explain, Write tests, Build a request, each "Same as default" or a provider and model.

**The "data leaves this computer" notice**

- Before the first use of a feature with a hosted provider, once per provider: "This sends the request and its
  response to Anthropic. Secret values are hidden first (•••); other content is sent as it is." With a local
  provider: "This runs on your computer. Nothing is sent anywhere."
- The per-feature text is in `features` (`GET /api/ai/settings`); the switches are `features.<name>`.
- "Hide secret values before sending" (`maskSecrets`), on by default, with: "Turn off only if a model needs the
  real values; they will be sent to the provider."

**Chat panel states**

| State | From | Shows |
|---|---|---|
| Not set up | no provider is `configured` | "Connect a model to use the assistant" and a button to Settings → AI |
| Idle | | the input |
| Sending | after `POST /api/ai/chat` | a Stop button (calls `/cancel`) |
| Waiting on the provider | `notice` `waiting` | "Anthropic asked to wait 12 s" |
| Thinking | `thinking` events, or `start` with no `text` yet | a quiet "Thinking…" (the summary, if the user opens it) |
| Answering | `text` events | the text as it arrives |
| Calling a tool | `tool_call_start` … `tool_call_end` | "Sending Get user…"; arguments on request; an approval prompt for tools that change something |
| Stopped | `stop` `cancelled` | what arrived, marked "Stopped" |
| Cut off | `stop` `max_tokens` | what arrived, with "Continue" |
| Declined | `stop` `refusal` / `content_filter` | the model's text, or "The model declined this request" |
| Failed | `error` | the message; "Try again" for `rate_limited`, `overloaded`, `network`, `timeout`; a link to Settings for `no_key`, `auth`, `quota`; "Start a new chat" for `context_too_long` |
| Notice | `notice` `tools_dropped`, `temperature_ignored` | a muted line under the answer |

Show `usage` per answer on request (tokens in and out, and how much came from the cache).

## How it was checked

- `python3 test_server.py` runs `test_ai.py` (41 tests). A fake provider on `http.server` answers every format with
  shapes copied from the documentation: Anthropic's "Streaming request with tool use" and error bodies, OpenAI's
  Responses function-call stream and Chat Completions stream example, and a tool-call stream captured from a real
  Ollama. Covered for each format: streamed text, a tool call with streamed argument JSON, parallel tool calls, a
  whole (non-streamed) answer, the tool-result round trip in the provider's own shape, errors (401, 404, 429 with and
  without a short Retry-After, quota, context too long, 529, an error mid-stream), cancelling mid-stream (the fake
  provider sees the connection close), refused redirects, and the user's proxy being used.
- A sentinel key is run through every route, in every failure scenario, in all three answer modes (over 300
  responses): it never appears in an answer, in the settings file, or in the data folder; it does reach the fake
  provider, in headers only.
- Imported data can't change settings; masking is checked on the bytes the fake provider receives.
- **Live:** Ollama (installed in the session) with `qwen2.5:1.5b`: the model list, the test call, a streamed chat, a
  streamed tool call, and the follow-up turn after the tool result all worked through `backend/ai`.
- **Not live-tested:** Anthropic, OpenAI, Gemini, Azure, OpenRouter, Groq, Mistral, LM Studio (no keys or installs in
  the session). The system key stores are exercised by one round-trip test that runs on CI's macOS and Windows.

## Open questions

1. **Gemini's native API.** If thought signatures or newer features don't work well through the OpenAI-compatible
   endpoint, a fourth wire format for Google's Interactions API is the next step. Needs a key to judge.
2. **Linux without a keyring.** Today: environment variables only. Is an encrypted file with a passphrase wanted?
3. **Masking is shared with MCP in spirit but not in code.** `masking.saved_secrets` and `text_masker` here, and
   `backend/mcp/context.py` on the `mcp-core` branch, find saved secrets the same way. Once both are in `mcp-ai`,
   MCP should use the functions in `masking.py`.
4. **Refusal fallback on Claude** is on by default for the models that have it, as Anthropic's guidance says. It
   uses a beta header; an organisation that hasn't enabled it would get a 400 and should set `refusalFallback: false`.
5. **Per-request effort and thinking display** are passed through only as `effort`. Showing Claude's reasoning
   summary needs `thinking.display`, which only some models accept; left for when the chat panel wants it.
6. **Token and cost limits per feature** (a monthly cap, a per-chat cap) are not here; `usage` gives the loop what
   it needs to enforce one.
