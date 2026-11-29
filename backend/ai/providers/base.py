"""What every provider module shares: the normalized messages going in, the normalized events coming out, and the
mapping of a provider's errors to ApiMan's (docs/ai.md → The chat interface).

Messages in (a list, oldest first):
    {"role": "user", "content": "text" | [{"type": "text", "text"}, {"type": "image", "mediaType", "data": base64}]}
    {"role": "assistant", "content": "text", "toolCalls": [{"id", "name", "arguments": {…}}], "raw": …}
    {"role": "tool", "toolCallId", "name", "content": "text", "isError": bool}
"raw" is the assistant turn exactly as its provider sent it (reasoning blocks, signatures). A loop passes the message
from the stop event back untouched; raw is replayed only to the provider and wire that produced it.

Tools in: [{"name", "description", "parameters": JSON Schema}].

Events out, in order:
    {"type": "start", "provider", "model"}
    {"type": "text", "text"}                       a piece of the answer
    {"type": "thinking", "text"}                   a piece of the model's reasoning summary, where a provider gives one
    {"type": "tool_call_start", "index", "id", "name"}
    {"type": "tool_call_delta", "index", "arguments"}      a piece of the arguments' JSON text
    {"type": "tool_call_end", "index", "id", "name", "arguments": {…} | None, "error"}   error: why the JSON didn't parse
    {"type": "notice", "code", "message"}          something was left out or changed (tools, temperature)
    {"type": "usage", "input", "output", "cacheRead", "cacheWrite"}
    {"type": "stop", "reason", "message"}          reason: end | tool_calls | max_tokens | refusal | content_filter | cancelled
    {"type": "error", "code", "message", "status", "retryAfter"}       instead of stop
"""
import json
import re

from ..outbound import AiError, clean, retry_after

TOO_LONG = re.compile(r"(?i)prompt is too long|context[ _]length|context window|maximum context|too many tokens|exceeds? the (maximum|model'?s)|input is too long|"
                      r"reduce the length|max(imum)? (input )?tokens? (limit|exceeded)|request too large for model")
NO_TOOLS = re.compile(r"(?i)does not support tools|tools? (is|are) not supported|tool use is not supported|function calling is not (supported|enabled)|"
                      r"no endpoints found that support tool|tool_choice.*not supported")


class Turn:
    """One assistant turn being put together from a stream: text, tool calls by index, usage, why it stopped."""

    def __init__(self, provider, wire, model, provider_name=None):
        self.provider, self.wire, self.model, self.provider_name = provider, wire, model, provider_name or provider
        self.text, self.calls, self.usage, self.reason, self.raw = [], {}, {}, None, None

    # ---- events
    def say(self, text):
        if text:
            self.text.append(text)
            yield {"type": "text", "text": text}

    def call_start(self, index, call_id, name):
        self.calls[index] = {"id": call_id or f"call_{index}", "name": name or "", "json": []}
        yield {"type": "tool_call_start", "index": index, "id": self.calls[index]["id"], "name": name or ""}

    def call_delta(self, index, piece):
        if piece and index in self.calls:
            self.calls[index]["json"].append(piece)
            yield {"type": "tool_call_delta", "index": index, "arguments": piece}

    def call_end(self, index, arguments=None):
        """Ends a tool call. Its arguments are parsed here, once: a model can send JSON that is cut off or wrong,
        and the caller must hear that instead of getting half an object."""
        c = self.calls.get(index)
        if not c or c.get("done"):
            return
        c["done"] = True
        text = arguments if isinstance(arguments, str) else "".join(c["json"])
        error = None
        if isinstance(arguments, dict):
            parsed = arguments
        else:
            try:
                parsed = json.loads(text) if text.strip() else {}
                if not isinstance(parsed, dict):
                    parsed, error = None, "The arguments aren't a JSON object."
            except ValueError as e:
                parsed, error = None, f"The arguments aren't valid JSON ({e})."
        c["arguments"], c["error"], c["text"] = parsed, error, text
        yield {"type": "tool_call_end", "index": index, "id": c["id"], "name": c["name"], "arguments": parsed, **({"error": error} if error else {})}

    def finish(self):
        for index in sorted(self.calls):
            yield from self.call_end(index)
        if self.usage:
            yield {"type": "usage", **{k: self.usage.get(k, 0) for k in ("input", "output", "cacheRead", "cacheWrite")}}
        calls = [{"id": c["id"], "name": c["name"], "arguments": c["arguments"], **({"error": c["error"]} if c["error"] else {})} for _, c in sorted(self.calls.items())]
        reason = self.reason or ("tool_calls" if calls else "end")
        if calls and reason == "end":
            reason = "tool_calls"
        message = {"role": "assistant", "content": "".join(self.text), **({"toolCalls": calls} if calls else {}),
                   **({"raw": {"provider": self.provider, "wire": self.wire, "model": self.model, "content": self.raw}} if self.raw is not None else {})}
        yield {"type": "stop", "reason": reason, "message": message}


def text_of(content):
    if isinstance(content, str):
        return content
    return "".join(p.get("text", "") for p in content or [] if isinstance(p, dict) and p.get("type") == "text")


def raw_for(message, provider, wire):
    """The provider-native assistant turn to replay, when this message came from this provider and wire."""
    raw = message.get("raw")
    if isinstance(raw, dict) and raw.get("provider") == provider and raw.get("wire") == wire and raw.get("content") is not None:
        return raw["content"]
    return None


def check_messages(messages):
    if not isinstance(messages, list) or not messages:
        raise ValueError("messages is a list with at least one message.")
    for m in messages:
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant", "tool"):
            raise ValueError('Each message has a role: "user", "assistant" or "tool".')
        if m["role"] == "tool" and not isinstance(m.get("toolCallId"), str):
            raise ValueError("A tool message names the call it answers (toolCallId).")
        if m["role"] != "assistant" and not isinstance(m.get("content"), (str, list)):
            raise ValueError("A message's content is text, or a list of text and image parts.")
    if messages[0]["role"] != "user":
        raise ValueError("The first message is the user's.")


def check_tools(tools):
    for t in tools or []:
        if not isinstance(t, dict) or not isinstance(t.get("name"), str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", t["name"]) or not isinstance(t.get("parameters", {}), dict):
            raise ValueError('Each tool is {"name", "description", "parameters": a JSON Schema object}; names are letters, digits, _ - . (at most 64).')


def provider_message(data):
    """The human-readable message in a provider's error body, whatever its shape."""
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err.get("type") or err.get("code") or "")
        if isinstance(err, str):
            return err
        return str(data.get("message") or data.get("detail") or "")
    return str(data or "")


def error_from(resp, provider, model, key=None):
    """The AiError for a provider's 4xx/5xx answer."""
    status, headers = resp.status, resp.headers
    try:
        raw = resp.resp.read(64 * 1024)
    except (OSError, ValueError):
        raw = b""
    resp.close()
    try:
        data = json.loads(raw)
    except ValueError:
        data = raw.decode("utf-8", "replace")
    said = clean(provider_message(data), key).strip()
    name = provider["name"]
    tail = f" {name} said: {said}" if said else ""
    code = (data.get("error") or {}).get("code") if isinstance(data, dict) and isinstance(data.get("error"), dict) else None
    kind = (data.get("error") or {}).get("type") if isinstance(data, dict) and isinstance(data.get("error"), dict) else None
    if status == 429:
        wait = retry_after(headers)
        if kind == "insufficient_quota" or code == "insufficient_quota" or "enforced_spend_limit" in json.dumps(data if isinstance(data, dict) else {}):
            return AiError("quota", f"{name} refused the request: the account is out of credit or over its spending limit.{tail}", status)
        return AiError("rate_limited", f"{name} is rate-limiting requests" + (f": try again in {wait:.0f} s." if wait is not None else ": try again shortly.") + tail, status, wait)
    if status in (401, 403):
        return AiError("auth", f"{name} didn't accept the API key (wrong, expired, or not allowed to use this)." + tail, status)
    if status in (400, 413, 422) and (TOO_LONG.search(said) or code in ("context_length_exceeded", "string_above_max_length") or status == 413):
        return AiError("context_too_long", f"The conversation is too long for {model}: start a new one, or remove earlier messages or large responses from it.{tail}", status)
    if status in (400, 404, 422) and NO_TOOLS.search(said):
        return AiError("tools_unsupported", f"{model} can't use tools, and this request needs them: choose a model that supports tool calling.{tail}", status)
    if status == 404:
        return AiError("not_found", f"{name} doesn't know the model {model!r}, or the base URL is wrong.{tail}", status)
    if status in (400, 422):
        return AiError("bad_request", f"{name} refused the request.{tail}", status)
    if status in (500, 502, 503, 504, 529):
        return AiError("overloaded" if status in (503, 529) else "provider_error", f"{name} had a problem ({status}): try again in a moment.{tail}", status, retry_after(headers))
    return AiError("provider_error", f"{name} answered {status}.{tail}", status)
