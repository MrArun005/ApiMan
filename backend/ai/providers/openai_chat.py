"""OpenAI's Chat Completions format (POST …/chat/completions): the format every compatible endpoint speaks — Ollama,
LM Studio, OpenRouter, Groq, Mistral, vLLM, LiteLLM, Gemini's OpenAI endpoint, Azure — and OpenAI itself.

- The system prompt is the first message; tools are {"type": "function", "function": {name, description, parameters}}.
- A streamed tool call arrives in pieces keyed by `index`: the id and name once, then fragments of the arguments'
  JSON text. Several indexes in one answer are parallel calls.
- The assistant turn is replayed as received ("raw"), so fields a provider adds to a tool call (Gemini's thought
  signature) go back with it.
- OpenAI and Azure take `max_completion_tokens`; other servers know only `max_tokens`. A temperature is passed on
  only to servers that take one (OpenAI's and Gemini's current models don't).
"""
import json

from ..outbound import AiError, clean
from .base import raw_for, text_of

WIRE = "chat"
STOP = {"stop": "end", "tool_calls": "tool_calls", "function_call": "tool_calls", "length": "max_tokens", "content_filter": "content_filter"}
NO_TEMPERATURE = ("openai", "azure", "gemini")


def auth(key, provider=None):
    if not key:
        return {}
    return {"api-key": key} if provider and provider["kind"] == "azure" else {"Authorization": f"Bearer {key}"}


def url(provider, model):
    base = provider["base"]
    if provider["kind"] == "azure":
        if provider.get("apiVersion") and provider.get("deployment"):  # the dated route of older resources
            return f"{base}/openai/deployments/{provider['deployment']}/chat/completions?api-version={provider['apiVersion']}"
        return f"{base}/openai/v1/chat/completions"
    return f"{base}/chat/completions"


def _content(content):
    if isinstance(content, str):
        return content
    out = []
    for part in content or []:
        if part.get("type") == "text":
            out.append({"type": "text", "text": part.get("text", "")})
        elif part.get("type") == "image":
            out.append({"type": "image_url", "image_url": {"url": f"data:{part.get('mediaType', 'image/png')};base64,{part.get('data', '')}"}})
    return out


def _messages(provider, messages, system):
    out = [{"role": "system", "content": system}] if system else []
    for m in messages:
        if m["role"] == "user":
            out.append({"role": "user", "content": _content(m["content"])})
        elif m["role"] == "assistant":
            raw = raw_for(m, provider["id"], WIRE)
            if raw is not None:
                out.append(raw)
                continue
            msg = {"role": "assistant", "content": text_of(m.get("content")) or None}
            if m.get("toolCalls"):
                msg["tool_calls"] = [{"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": json.dumps(c.get("arguments") or {})}} for c in m["toolCalls"]]
            out.append(msg)
        else:
            out.append({"role": "tool", "tool_call_id": m["toolCallId"], "content": text_of(m["content"]) if not m.get("isError") else f"Error: {text_of(m['content'])}"})
    return out


def request(provider, model, messages, tools, system, stream, max_tokens, temperature, options):
    notices = []
    body = {"model": model, "messages": _messages(provider, messages, system)}
    if tools:
        body["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""), "parameters": t.get("parameters") or {"type": "object", "properties": {}}}} for t in tools]
    if max_tokens:
        body["max_completion_tokens" if provider["kind"] in ("openai", "azure") else "max_tokens"] = int(max_tokens)
    if temperature is not None:
        if provider["kind"] in NO_TEMPERATURE:
            notices.append({"type": "notice", "code": "temperature_ignored", "message": f"{provider['name']}'s current models ignore or reject a temperature; the request was sent without it."})
        else:
            body["temperature"] = float(temperature)
    if stream:
        body["stream"] = True
        body["stream_options"] = {"include_usage": True}
    return "POST", url(provider, model), {}, body, notices


def _usage(turn, usage):
    if isinstance(usage, dict):
        if isinstance(usage.get("prompt_tokens"), int):
            turn.usage["input"] = usage["prompt_tokens"]
        if isinstance(usage.get("completion_tokens"), int):
            turn.usage["output"] = usage["completion_tokens"]
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") if isinstance(usage.get("prompt_tokens_details"), dict) else None
        if isinstance(cached, int):
            turn.usage["cacheRead"] = cached


def stream(resp, turn, key=None):
    calls = {}  # index -> the tool call as the provider sent it, for the replay
    extra = {}
    for name, data in resp.events():
        if data.strip() == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except ValueError:
            continue
        if isinstance(chunk.get("error"), (dict, str)):  # some servers report a failure inside the stream
            err = chunk["error"]
            raise AiError("provider_error", f"{turn.provider_name} stopped mid-answer: {clean(err.get('message') if isinstance(err, dict) else err, key)}")
        turn.model = chunk.get("model") or turn.model
        _usage(turn, chunk.get("usage"))
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            if isinstance(delta.get("content"), str):
                yield from turn.say(delta["content"])
            thought = delta.get("reasoning_content") or delta.get("reasoning")
            if isinstance(thought, str) and thought:
                yield {"type": "thinking", "text": thought}
            for tc in delta.get("tool_calls") or []:
                i = tc.get("index", 0)
                fn = tc.get("function") or {}
                if i not in calls:
                    calls[i] = {**{k: v for k, v in tc.items() if k not in ("index", "function")}, "type": tc.get("type") or "function", "function": {"name": "", "arguments": ""}}
                    yield from turn.call_start(i, tc.get("id"), fn.get("name"))
                    calls[i]["id"] = turn.calls[i]["id"]
                else:
                    calls[i].update({k: v for k, v in tc.items() if k not in ("index", "function", "id", "type") and v is not None})
                if fn.get("name"):
                    calls[i]["function"]["name"] = fn["name"]
                    turn.calls[i]["name"] = fn["name"]
                if isinstance(fn.get("arguments"), str) and fn["arguments"]:
                    calls[i]["function"]["arguments"] += fn["arguments"]
                    yield from turn.call_delta(i, fn["arguments"])
            for k, v in delta.items():
                if k not in ("content", "tool_calls", "role", "reasoning_content", "reasoning", "refusal") and v is not None:
                    extra[k] = v
            if isinstance(delta.get("refusal"), str) and delta["refusal"]:
                turn.reason = "refusal"
                yield from turn.say(delta["refusal"])
            if choice.get("finish_reason"):
                turn.reason = turn.reason if turn.reason == "refusal" else STOP.get(choice["finish_reason"], "end")
    for i in sorted(calls):
        yield from turn.call_end(i)
    turn.raw = {"role": "assistant", "content": "".join(turn.text) or None, **extra,
                **({"tool_calls": [calls[i] for i in sorted(calls)]} if calls else {})}


def whole(data, turn, key=None):
    turn.model = data.get("model") or turn.model
    _usage(turn, data.get("usage"))
    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    if isinstance(msg.get("content"), str):
        yield from turn.say(msg["content"])
    for i, tc in enumerate(msg.get("tool_calls") or []):
        fn = tc.get("function") or {}
        yield from turn.call_start(i, tc.get("id"), fn.get("name"))
        yield from turn.call_end(i, fn.get("arguments") if isinstance(fn.get("arguments"), (str, dict)) else "")
    turn.reason = STOP.get(choice.get("finish_reason"), "end")
    turn.raw = {k: v for k, v in msg.items() if k in ("role", "content", "tool_calls") or k.startswith("extra")}
    turn.raw.setdefault("role", "assistant")


def models(provider, fetch):
    """The server's model list. Ollama's own list (/api/tags) also says how large each model is and its context."""
    base = provider["base"]
    if provider["kind"] == "ollama":
        root = base[:-3] if base.endswith("/v1") else base
        data = fetch("GET", root + "/api/tags", {})
        return [{"id": m["name"], "name": m["name"], **({"context": m["details"]["context_length"]} if isinstance((m.get("details") or {}).get("context_length"), int) else {})}
                for m in data.get("models") or [] if isinstance(m, dict) and isinstance(m.get("name"), str)]
    path = "/openai/v1/models" if provider["kind"] == "azure" else "/models"
    data = fetch("GET", base + path, {})
    rows = data.get("data") if isinstance(data, dict) else data
    return [{"id": m["id"], "name": m.get("name") or m.get("display_name") or m["id"],
             **({"context": m["context_length"]} if isinstance(m.get("context_length"), int) else {})}
            for m in rows or [] if isinstance(m, dict) and isinstance(m.get("id"), str)]
