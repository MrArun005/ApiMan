"""Anthropic's Messages API (POST /v1/messages), by plain HTTP: tool use, streaming, prompt caching.

Request shape and stream events follow platform.claude.com/docs (API version 2026-10-21):
- `system` is top-level; tools are {name, description, input_schema}; a tool's result goes back as a `tool_result`
  block in a user message, and the results of calls made together go back in ONE user message.
- This API version rejects temperature/top_p/top_k on every model, so a temperature asked for is left out (a notice
  says so). Thinking is left to the model's default (adaptive on current models).
- The assistant turn is replayed exactly as received ("raw"): thinking blocks carry signatures the API checks.
- Prompt caching: the system prompt and the tool list are marked as a cacheable prefix, and the conversation is
  cached automatically up to its last block, so a long tool loop pays for its history once.
- Streaming with tools sets eager_input_streaming, so large arguments arrive as they are written; the arguments are
  therefore parsed and checked here (base.Turn.call_end), never assumed complete.
"""
import json

from ..outbound import AiError, clean
from .base import raw_for, text_of

VERSION = "2026-10-21"
REFUSAL_FALLBACK = {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}  # models with server-side fallback on a refusal
FALLBACK_BETA = "server-side-fallback-2026-07-01"
STOP = {"end_turn": "end", "stop_sequence": "end", "tool_use": "tool_calls", "max_tokens": "max_tokens", "refusal": "refusal", "pause_turn": "end"}
WIRE = "anthropic"


def auth(key, provider=None):
    return {"x-api-key": key} if key else {}


def _content(content):
    if isinstance(content, str):
        return content
    out = []
    for part in content or []:
        if part.get("type") == "text":
            out.append({"type": "text", "text": part.get("text", "")})
        elif part.get("type") == "image":
            out.append({"type": "image", "source": {"type": "base64", "media_type": part.get("mediaType", "image/png"), "data": part.get("data", "")}})
    return out


def _messages(provider, messages):
    out = []
    for m in messages:
        if m["role"] == "user":
            out.append({"role": "user", "content": _content(m["content"])})
        elif m["role"] == "assistant":
            raw = raw_for(m, provider["id"], WIRE)
            if raw is not None:
                out.append({"role": "assistant", "content": raw})
                continue
            blocks = [{"type": "text", "text": text_of(m.get("content"))}] if text_of(m.get("content")) else []
            blocks += [{"type": "tool_use", "id": c["id"], "name": c["name"], "input": c.get("arguments") or {}} for c in m.get("toolCalls") or []]
            if blocks:
                out.append({"role": "assistant", "content": blocks})
        else:  # tool results: every result of one assistant turn in a single user message
            block = {"type": "tool_result", "tool_use_id": m["toolCallId"], "content": text_of(m["content"]), **({"is_error": True} if m.get("isError") else {})}
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list) and out[-1]["content"] and out[-1]["content"][0].get("type") == "tool_result":
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
    return out


def request(provider, model, messages, tools, system, stream, max_tokens, temperature, options):
    notices = []
    body = {"model": model, "max_tokens": int(max_tokens or (64000 if stream else 16000)), "messages": _messages(provider, messages),
            "cache_control": {"type": "ephemeral"}}  # caches the conversation up to its last block
    if system:
        body["system"] = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
    if tools:
        body["tools"] = [{"name": t["name"], "description": t.get("description", ""), "input_schema": t.get("parameters") or {"type": "object", "properties": {}},
                          **({"eager_input_streaming": True} if stream else {})} for t in tools]
        body["tools"][-1]["cache_control"] = {"type": "ephemeral"}  # the tool list is the stable start of every request
    if temperature is not None:
        notices.append({"type": "notice", "code": "temperature_ignored", "message": "Claude's API no longer takes a temperature; the request was sent without it."})
    if options.get("effort") in ("low", "medium", "high", "xhigh", "max"):
        body["output_config"] = {"effort": options["effort"]}
    headers = {"anthropic-version": VERSION}
    if model in REFUSAL_FALLBACK and options.get("refusalFallback", True):  # a declined request is re-run on a fallback model in the same call
        body["fallbacks"] = "default"
        headers["anthropic-beta"] = FALLBACK_BETA
    if stream:
        body["stream"] = True
    return "POST", provider["base"] + "/v1/messages", headers, body, notices


def _usage(turn, usage):
    if isinstance(usage, dict):
        for src, dst in (("input_tokens", "input"), ("output_tokens", "output"), ("cache_read_input_tokens", "cacheRead"), ("cache_creation_input_tokens", "cacheWrite")):
            if isinstance(usage.get(src), int):
                turn.usage[dst] = usage[src]


def stream(resp, turn, key=None):
    blocks, kinds = {}, {}  # index -> the content block being rebuilt, for the replay
    for name, data in resp.events():
        try:
            ev = json.loads(data)
        except ValueError:
            continue
        kind = ev.get("type")
        if kind == "message_start":
            _usage(turn, (ev.get("message") or {}).get("usage"))
            turn.model = (ev.get("message") or {}).get("model") or turn.model
        elif kind == "content_block_start":
            i, block = ev.get("index"), dict(ev.get("content_block") or {})
            blocks[i], kinds[i] = block, block.get("type")
            if block.get("type") == "tool_use":
                block["_json"] = []
                yield from turn.call_start(i, block.get("id"), block.get("name"))
            elif block.get("type") == "text" and block.get("text"):
                yield from turn.say(block["text"])
        elif kind == "content_block_delta":
            i, delta = ev.get("index"), ev.get("delta") or {}
            block = blocks.get(i)
            if block is None:
                continue
            if delta.get("type") == "text_delta":
                block["text"] = block.get("text", "") + delta.get("text", "")
                yield from turn.say(delta.get("text", ""))
            elif delta.get("type") == "input_json_delta":
                block["_json"].append(delta.get("partial_json", ""))
                yield from turn.call_delta(i, delta.get("partial_json", ""))
            elif delta.get("type") == "thinking_delta":
                block["thinking"] = block.get("thinking", "") + delta.get("thinking", "")
                if delta.get("thinking"):
                    yield {"type": "thinking", "text": delta["thinking"]}
            elif delta.get("type") == "signature_delta":
                block["signature"] = block.get("signature", "") + delta.get("signature", "")
        elif kind == "content_block_stop":
            i = ev.get("index")
            block = blocks.get(i)
            if block is not None and block.get("type") == "tool_use":
                text = "".join(block.pop("_json"))
                yield from turn.call_end(i, text)
                block["input"] = turn.calls[i]["arguments"] if turn.calls[i]["arguments"] is not None else {}
        elif kind == "message_delta":
            _usage(turn, ev.get("usage"))
            reason = (ev.get("delta") or {}).get("stop_reason")
            if reason:
                turn.reason = STOP.get(reason, "end")
        elif kind == "error":
            err = ev.get("error") or {}
            code = {"overloaded_error": "overloaded", "rate_limit_error": "rate_limited", "authentication_error": "auth"}.get(err.get("type"), "provider_error")
            raise AiError(code, f"Claude stopped mid-answer: {clean(err.get('message') or err.get('type') or 'an error', key)}")
        # ping, message_stop and event types added later: nothing to do
    turn.raw = [{k: v for k, v in blocks[i].items() if k != "_json"} for i in sorted(blocks)]


def whole(data, turn, key=None):
    turn.model = data.get("model") or turn.model
    _usage(turn, data.get("usage"))
    for i, block in enumerate(data.get("content") or []):
        if block.get("type") == "text":
            yield from turn.say(block.get("text", ""))
        elif block.get("type") == "tool_use":
            yield from turn.call_start(i, block.get("id"), block.get("name"))
            yield from turn.call_end(i, block.get("input") if isinstance(block.get("input"), dict) else {})
        elif block.get("type") == "thinking" and block.get("thinking"):
            yield {"type": "thinking", "text": block["thinking"]}
    turn.reason = STOP.get(data.get("stop_reason"), "end")
    turn.raw = data.get("content") or []


def models(provider, fetch):
    """Every model the key can use (GET /v1/models, paged)."""
    out, after = [], None
    for _ in range(10):
        data = fetch("GET", provider["base"] + "/v1/models?limit=100" + (f"&after_id={after}" if after else ""), {"anthropic-version": VERSION})
        for m in data.get("data") or []:
            if isinstance(m, dict) and isinstance(m.get("id"), str):
                out.append({"id": m["id"], "name": m.get("display_name") or m["id"], **({"context": m["max_input_tokens"]} if isinstance(m.get("max_input_tokens"), int) and m["max_input_tokens"] else {})})
        after = data.get("last_id")
        if not data.get("has_more") or not after:
            break
    return out
