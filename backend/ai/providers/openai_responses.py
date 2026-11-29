"""OpenAI's Responses API (POST …/responses), for OpenAI and Azure OpenAI.

Why it is here as well as Chat Completions: OpenAI's own model pages (checked 2026-11-29) say to use the Responses API
for function calling, and that Chat Completions takes tools only with reasoning turned off, which the current
flagship models refuse. So an assistant that calls tools on OpenAI's models needs this format. Every other
compatible server is reached through Chat Completions (openai_chat.py).

- Stateless: `store: false`, and the whole conversation is sent each time. The output items of an answer (reasoning
  items with their encrypted content, function calls) are replayed as received ("raw").
- `instructions` carries the system prompt; tools are flat {"type": "function", name, description, parameters}; a
  tool's result goes back as a {"type": "function_call_output", call_id, output} item.
- The stream is typed events: response.output_item.added / response.function_call_arguments.delta / …done /
  response.output_text.delta / response.completed (or .incomplete, .failed).
"""
import json

from ..outbound import AiError, clean
from .base import raw_for, text_of

WIRE = "responses"


def auth(key, provider=None):
    if not key:
        return {}
    return {"api-key": key} if provider and provider["kind"] == "azure" else {"Authorization": f"Bearer {key}"}


def url(provider):
    return provider["base"] + ("/openai/v1/responses" if provider["kind"] == "azure" else "/responses")


def _content(content):
    if isinstance(content, str):
        return content
    out = []
    for part in content or []:
        if part.get("type") == "text":
            out.append({"type": "input_text", "text": part.get("text", "")})
        elif part.get("type") == "image":
            out.append({"type": "input_image", "image_url": f"data:{part.get('mediaType', 'image/png')};base64,{part.get('data', '')}"})
    return out


def _input(provider, messages):
    out = []
    for m in messages:
        if m["role"] == "user":
            out.append({"role": "user", "content": _content(m["content"])})
        elif m["role"] == "assistant":
            raw = raw_for(m, provider["id"], WIRE)
            if raw is not None:
                out.extend(raw)
                continue
            if text_of(m.get("content")):
                out.append({"role": "assistant", "content": text_of(m["content"])})
            for c in m.get("toolCalls") or []:
                out.append({"type": "function_call", "call_id": c["id"], "name": c["name"], "arguments": json.dumps(c.get("arguments") or {})})
        else:
            out.append({"type": "function_call_output", "call_id": m["toolCallId"], "output": text_of(m["content"]) if not m.get("isError") else f"Error: {text_of(m['content'])}"})
    return out


def request(provider, model, messages, tools, system, stream, max_tokens, temperature, options):
    notices = []
    body = {"model": model, "input": _input(provider, messages), "store": False}
    if system:
        body["instructions"] = system
    if tools:
        body["tools"] = [{"type": "function", "name": t["name"], "description": t.get("description", ""), "parameters": t.get("parameters") or {"type": "object", "properties": {}}} for t in tools]
    if max_tokens:
        body["max_output_tokens"] = int(max_tokens)
    if temperature is not None:
        notices.append({"type": "notice", "code": "temperature_ignored", "message": "OpenAI's current models don't take a temperature; the request was sent without it."})
    if options.get("effort") in ("low", "medium", "high", "xhigh", "max"):
        body["reasoning"] = {"effort": options["effort"]}
    if stream:
        body["stream"] = True
    return "POST", url(provider), {}, body, notices


def _usage(turn, usage):
    if isinstance(usage, dict):
        if isinstance(usage.get("input_tokens"), int):
            turn.usage["input"] = usage["input_tokens"]
        if isinstance(usage.get("output_tokens"), int):
            turn.usage["output"] = usage["output_tokens"]
        cached = (usage.get("input_tokens_details") or {}).get("cached_tokens") if isinstance(usage.get("input_tokens_details"), dict) else None
        if isinstance(cached, int):
            turn.usage["cacheRead"] = cached


def _finish(turn, response):
    """The end of an answer: usage, why it stopped, and its output items for the replay."""
    turn.model = response.get("model") or turn.model
    _usage(turn, response.get("usage"))
    if response.get("status") == "incomplete":
        why = (response.get("incomplete_details") or {}).get("reason")
        turn.reason = "max_tokens" if why == "max_output_tokens" else "content_filter" if why == "content_filter" else "end"
    if isinstance(response.get("output"), list) and response["output"]:
        turn.raw = response["output"]


def stream(resp, turn, key=None):
    items = {}  # output_index -> the item, for the replay when the final event carries none
    for name, data in resp.events():
        if data.strip() == "[DONE]":
            break
        try:
            ev = json.loads(data)
        except ValueError:
            continue
        kind = ev.get("type") or name
        i = ev.get("output_index", 0)
        if kind == "response.output_item.added":
            item = ev.get("item") or {}
            items[i] = item
            if item.get("type") == "function_call":
                yield from turn.call_start(i, item.get("call_id") or item.get("id"), item.get("name"))
        elif kind == "response.output_text.delta":
            yield from turn.say(ev.get("delta", ""))
        elif kind == "response.refusal.delta":
            turn.reason = "refusal"
            yield from turn.say(ev.get("delta", ""))
        elif kind in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
            if ev.get("delta"):
                yield {"type": "thinking", "text": ev["delta"]}
        elif kind == "response.function_call_arguments.delta":
            yield from turn.call_delta(i, ev.get("delta", ""))
        elif kind == "response.function_call_arguments.done":
            yield from turn.call_end(i, ev.get("arguments") if isinstance(ev.get("arguments"), str) else None)
        elif kind == "response.output_item.done":
            item = ev.get("item") or {}
            items[i] = item
            if item.get("type") == "function_call":
                yield from turn.call_end(i, item.get("arguments") if isinstance(item.get("arguments"), str) else None)
        elif kind in ("response.completed", "response.incomplete"):
            _finish(turn, ev.get("response") or {})
        elif kind in ("response.failed", "error"):
            err = (ev.get("response") or {}).get("error") or ev.get("error") or ev
            msg = err.get("message") if isinstance(err, dict) else str(err)
            code = err.get("code") if isinstance(err, dict) else None
            raise AiError("rate_limited" if code == "rate_limit_exceeded" else "context_too_long" if code == "context_length_exceeded" else "provider_error",
                          f"{turn.provider_name} stopped mid-answer: {clean(msg or 'an error', key)}")
    if turn.raw is None and items:
        turn.raw = [items[k] for k in sorted(items)]


def whole(data, turn, key=None):
    for i, item in enumerate(data.get("output") or []):
        if item.get("type") == "message":
            for part in item.get("content") or []:
                if part.get("type") == "output_text":
                    yield from turn.say(part.get("text", ""))
                elif part.get("type") == "refusal":
                    turn.reason = "refusal"
                    yield from turn.say(part.get("refusal", ""))
        elif item.get("type") == "function_call":
            yield from turn.call_start(i, item.get("call_id") or item.get("id"), item.get("name"))
            yield from turn.call_end(i, item.get("arguments") if isinstance(item.get("arguments"), str) else "")
    _finish(turn, data)


def models(provider, fetch):
    data = fetch("GET", provider["base"] + ("/openai/v1/models" if provider["kind"] == "azure" else "/models"), {})
    return [{"id": m["id"], "name": m["id"]} for m in (data.get("data") or []) if isinstance(m, dict) and isinstance(m.get("id"), str)]
