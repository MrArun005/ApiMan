"""Self-check for backend/ai: every wire format against a fake provider whose answers are copied from the providers'
own documentation, errors, cancelling, redirects, masking, keys and the routes. Run by `python3 test_server.py`
(or alone: python3 test_ai.py). No network beyond localhost; no real key store is touched except in one round-trip
test that cleans up after itself."""
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from backend import config, http_handler, masking, netconfig, stores
from backend.ai import chat, keys, outbound, settings
from backend.ai.providers import anthropic, base, openai_chat, openai_responses

SENTINEL = "sk-SENTINEL-" + "k3y" * 8          # the API key: must never appear in anything ApiMan says or stores
SECRET = "env-secret-value-42"                 # a Secret variable of the data folder: must never be sent to a provider

# ---- Anthropic: "Streaming request with tool use", platform.claude.com/docs/en/build-with-claude/streaming (response, verbatim but shortened in the text deltas)
ANTHROPIC_TOOL_STREAM = '''event: message_start
data: {"type":"message_start","message":{"id":"msg_014p7gG3wDgGV9EUtLvnow3U","type":"message","role":"assistant","model":"claude-opus-5","stop_sequence":null,"usage":{"input_tokens":472,"output_tokens":2},"content":[],"stop_reason":null}}

event: content_block_start
data: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}

event: ping
data: {"type": "ping"}

event: content_block_delta
data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"Okay"}}

event: content_block_delta
data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":", let's check the weather for San Francisco, CA:"}}

event: content_block_stop
data: {"type":"content_block_stop","index":0}

event: content_block_start
data: {"type":"content_block_start","index":1,"content_block":{"type":"tool_use","id":"toolu_01T1x1fJ34qAmk2tNTrN7Up6","name":"get_weather","input":{}}}

event: content_block_delta
data: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":""}}

event: content_block_delta
data: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":"{\\"location\\":"}}

event: content_block_delta
data: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":" \\"San"}}

event: content_block_delta
data: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":" Francisc"}}

event: content_block_delta
data: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":"o,"}}

event: content_block_delta
data: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":" CA\\"}"}}

event: content_block_stop
data: {"type":"content_block_stop","index":1}

event: message_delta
data: {"type":"message_delta","delta":{"stop_reason":"tool_use","stop_sequence":null},"usage":{"output_tokens":89}}

event: message_stop
data: {"type":"message_stop"}

'''
# the same document's basic stream (curl/examples in the Claude API reference): text only
ANTHROPIC_TEXT_STREAM = '''event: message_start
data: {"type":"message_start","message":{"id":"msg_1","type":"message","role":"assistant","model":"claude-opus-5-5","content":[],"stop_reason":null,"usage":{"input_tokens":25,"output_tokens":1,"cache_read_input_tokens":2048,"cache_creation_input_tokens":0}}}

event: content_block_start
data: {"type":"content_block_start","index":0,"content_block":{"type":"thinking","thinking":"","signature":""}}

event: content_block_delta
data: {"type":"content_block_delta","index":0,"delta":{"type":"thinking_delta","thinking":""}}

event: content_block_delta
data: {"type":"content_block_delta","index":0,"delta":{"type":"signature_delta","signature":"EqQBCgIYAhIM1gbcDa9GJwZA2b3hGgxBdjrkzLoky3dl1pkiMOYds"}}

event: content_block_stop
data: {"type":"content_block_stop","index":0}

event: content_block_start
data: {"type":"content_block_start","index":1,"content_block":{"type":"text","text":""}}

event: content_block_delta
data: {"type":"content_block_delta","index":1,"delta":{"type":"text_delta","text":"Hello"}}

event: content_block_delta
data: {"type": "content_block_delta","index": 1,"delta": {"type": "text_delta", "text": " there"}}

event: content_block_stop
data: {"type":"content_block_stop","index":1}

event: message_delta
data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":12}}

event: message_stop
data: {"type":"message_stop"}

'''
ANTHROPIC_PARALLEL = ANTHROPIC_TOOL_STREAM.replace('event: message_delta', '''event: content_block_start
data: {"type":"content_block_start","index":2,"content_block":{"type":"tool_use","id":"toolu_02","name":"get_time","input":{}}}

event: content_block_delta
data: {"type":"content_block_delta","index":2,"delta":{"type":"input_json_delta","partial_json":"{\\"zone\\": \\"PST\\"}"}}

event: content_block_stop
data: {"type":"content_block_stop","index":2}

event: message_delta''')
ANTHROPIC_MID_ERROR = ANTHROPIC_TEXT_STREAM.split("event: content_block_stop\ndata: {\"type\":\"content_block_stop\",\"index\":1}")[0] + \
    'event: error\ndata: {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}\n\n'   # "Example error", same page
# error bodies: platform.claude.com/docs/en/api/errors
ANTHROPIC_TOO_LONG = {"type": "error", "error": {"type": "invalid_request_error", "message": "prompt is too long: 1203581 tokens > 1000000 maximum"}, "request_id": "req_011CSHoEeqs5C35K2UUqR7Fy"}

# ---- OpenAI Responses: "Streaming" in developers.openai.com/api/docs/guides/function-calling (verbatim), plus the lifecycle events of the streaming guide
RESPONSES_TOOL_STREAM = [
    {"type": "response.created", "response": {"id": "resp_1234xyz", "status": "in_progress", "model": "gpt-6.2-sol"}},
    {"type": "response.output_item.added", "response_id": "resp_1234xyz", "output_index": 0, "item": {"type": "function_call", "id": "fc_1234xyz", "call_id": "call_1234xyz", "name": "get_weather", "arguments": ""}},
    {"type": "response.function_call_arguments.delta", "response_id": "resp_1234xyz", "item_id": "fc_1234xyz", "output_index": 0, "delta": "{\""},
    {"type": "response.function_call_arguments.delta", "response_id": "resp_1234xyz", "item_id": "fc_1234xyz", "output_index": 0, "delta": "location"},
    {"type": "response.function_call_arguments.delta", "response_id": "resp_1234xyz", "item_id": "fc_1234xyz", "output_index": 0, "delta": "\":\""},
    {"type": "response.function_call_arguments.delta", "response_id": "resp_1234xyz", "item_id": "fc_1234xyz", "output_index": 0, "delta": "Paris"},
    {"type": "response.function_call_arguments.delta", "response_id": "resp_1234xyz", "item_id": "fc_1234xyz", "output_index": 0, "delta": ","},
    {"type": "response.function_call_arguments.delta", "response_id": "resp_1234xyz", "item_id": "fc_1234xyz", "output_index": 0, "delta": " France"},
    {"type": "response.function_call_arguments.delta", "response_id": "resp_1234xyz", "item_id": "fc_1234xyz", "output_index": 0, "delta": "\"}"},
    {"type": "response.function_call_arguments.done", "response_id": "resp_1234xyz", "item_id": "fc_1234xyz", "output_index": 0, "arguments": "{\"location\":\"Paris, France\"}"},
    {"type": "response.output_item.done", "response_id": "resp_1234xyz", "output_index": 0, "item": {"type": "function_call", "id": "fc_1234xyz", "call_id": "call_1234xyz", "name": "get_weather", "arguments": "{\"location\":\"Paris, France\"}"}},
    {"type": "response.completed", "response": {"id": "resp_1234xyz", "status": "completed", "model": "gpt-6.2-sol",
                                                "output": [{"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "gAAAAABencrypted"},
                                                           {"type": "function_call", "id": "fc_1234xyz", "call_id": "call_1234xyz", "name": "get_weather", "arguments": "{\"location\":\"Paris, France\"}"}],
                                                "usage": {"input_tokens": 75, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 1186, "output_tokens_details": {"reasoning_tokens": 1024}, "total_tokens": 1261}}},
]
RESPONSES_TEXT_STREAM = [
    {"type": "response.created", "response": {"id": "resp_2", "status": "in_progress"}},
    {"type": "response.output_item.added", "output_index": 0, "item": {"type": "message", "id": "msg_2", "role": "assistant", "content": []}},
    {"type": "response.output_text.delta", "output_index": 0, "content_index": 0, "delta": "Hello"},
    {"type": "response.output_text.delta", "output_index": 0, "content_index": 0, "delta": " there"},
    {"type": "response.output_item.done", "output_index": 0, "item": {"type": "message", "id": "msg_2", "role": "assistant", "content": [{"type": "output_text", "text": "Hello there"}]}},
    {"type": "response.completed", "response": {"id": "resp_2", "status": "completed", "model": "gpt-6.2-sol",
                                                "output": [{"type": "message", "id": "msg_2", "role": "assistant", "content": [{"type": "output_text", "text": "Hello there"}]}],
                                                "usage": {"input_tokens": 9, "output_tokens": 3}}},
]
RESPONSES_PARALLEL = RESPONSES_TOOL_STREAM[:-1] + [
    {"type": "response.output_item.added", "output_index": 1, "item": {"type": "function_call", "id": "fc_2", "call_id": "call_2", "name": "get_time", "arguments": ""}},
    {"type": "response.function_call_arguments.delta", "item_id": "fc_2", "output_index": 1, "delta": "{\"zone\": \"CET\"}"},
    {"type": "response.function_call_arguments.done", "item_id": "fc_2", "output_index": 1, "arguments": "{\"zone\": \"CET\"}"},
    {"type": "response.completed", "response": {"status": "completed", "model": "gpt-6.2-sol", "usage": {"input_tokens": 75, "output_tokens": 40},
                                                "output": [{"type": "function_call", "id": "fc_1234xyz", "call_id": "call_1234xyz", "name": "get_weather", "arguments": "{\"location\":\"Paris, France\"}"},
                                                           {"type": "function_call", "id": "fc_2", "call_id": "call_2", "name": "get_time", "arguments": "{\"zone\": \"CET\"}"}]}}]
RESPONSES_INCOMPLETE = RESPONSES_TEXT_STREAM[:4] + [{"type": "response.incomplete", "response": {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
                                                                                                "usage": {"input_tokens": 9, "output_tokens": 300}}}]

# ---- Chat Completions: the reference's stream example (developers.openai.com/api/reference … chat/completions/create, verbatim), then tool calls
CHAT_TEXT_STREAM = '''data: {"id":"chatcmpl-123","object":"chat.completion.chunk","created":1694268190,"model":"gpt-6.2-astra", "system_fingerprint": "fp_44709d6fcb", "choices":[{"index":0,"delta":{"role":"assistant","content":""},"logprobs":null,"finish_reason":null}]}

data: {"id":"chatcmpl-123","object":"chat.completion.chunk","created":1694268190,"model":"gpt-6.2-astra", "system_fingerprint": "fp_44709d6fcb", "choices":[{"index":0,"delta":{"content":"Hello"},"logprobs":null,"finish_reason":null}]}

: Intermediate chat completion chunks omitted.

data: {"id":"chatcmpl-123","object":"chat.completion.chunk","created":1694268190,"model":"gpt-6.2-astra", "system_fingerprint": "fp_44709d6fcb", "choices":[{"index":0,"delta":{"content":" there"},"logprobs":null,"finish_reason":null}]}

data: {"id":"chatcmpl-123","object":"chat.completion.chunk","created":1694268190,"model":"gpt-6.2-astra", "system_fingerprint": "fp_44709d6fcb", "choices":[{"index":0,"delta":{},"logprobs":null,"finish_reason":"stop"}]}

data: {"id":"chatcmpl-123","object":"chat.completion.chunk","created":1694268190,"model":"gpt-6.2-astra","choices":[],"usage":{"prompt_tokens":9,"completion_tokens":3,"total_tokens":12,"prompt_tokens_details":{"cached_tokens":4}}}

data: [DONE]

'''
# a tool call exactly as a local Ollama 0.x server streamed it in this session (captured from /v1/chat/completions, qwen2.5:1.5b)
CHAT_OLLAMA_TOOL = '''data: {"id":"chatcmpl-375","object":"chat.completion.chunk","created":1795937574,"model":"qwen2.5:1.5b","system_fingerprint":"fp_ollama","choices":[{"index":0,"delta":{"role":"assistant","content":"","tool_calls":[{"id":"call_rdpbq8hg","index":0,"type":"function","function":{"name":"get_weather","arguments":"{\\"location\\":\\"Paris\\"}"}}]},"finish_reason":null}]}

data: {"id":"chatcmpl-375","object":"chat.completion.chunk","created":1795937574,"model":"qwen2.5:1.5b","system_fingerprint":"fp_ollama","choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}

data: {"id":"chatcmpl-375","object":"chat.completion.chunk","created":1795937574,"model":"qwen2.5:1.5b","system_fingerprint":"fp_ollama","choices":[],"usage":{"prompt_tokens":155,"prompt_tokens_details":{"cached_tokens":18},"completion_tokens":20,"total_tokens":175}}

data: [DONE]

'''


def chat_chunk(delta, finish=None):
    return "data: " + json.dumps({"id": "chatcmpl-9", "object": "chat.completion.chunk", "created": 1, "model": "gpt-6.2-sol", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}) + "\n\n"


# arguments in fragments and two calls at once, built to the chunk schema (chat.completion.chunk → choices[].delta.tool_calls[]: index, id, type, function.name, function.arguments)
CHAT_PARALLEL = (chat_chunk({"role": "assistant", "content": None, "tool_calls": [{"index": 0, "id": "call_a", "type": "function", "function": {"name": "get_weather", "arguments": ""}}]})
                 + chat_chunk({"tool_calls": [{"index": 0, "function": {"arguments": "{\"loca"}}]}) + chat_chunk({"tool_calls": [{"index": 0, "function": {"arguments": "tion\": \"Paris, France\"}"}}]})
                 + chat_chunk({"tool_calls": [{"index": 1, "id": "call_b", "type": "function", "function": {"name": "get_time", "arguments": "{\"zone\""}, "extra_content": {"google": {"thought_signature": "SIG"}}}]})
                 + chat_chunk({"tool_calls": [{"index": 1, "function": {"arguments": ": \"CET\"}"}}]}) + chat_chunk({}, "tool_calls") + "data: [DONE]\n\n")
CHAT_BAD_JSON = (chat_chunk({"role": "assistant", "tool_calls": [{"index": 0, "id": "call_x", "type": "function", "function": {"name": "get_weather", "arguments": "{\"location\": \"Par"}}]})
                 + chat_chunk({}, "length") + "data: [DONE]\n\n")
TOOLS = [{"name": "get_weather", "description": "Get current weather for a location", "parameters": {"type": "object", "properties": {"location": {"type": "string", "description": "City name"}}, "required": ["location"]}},
         {"name": "get_time", "description": "The time in a zone", "parameters": {"type": "object", "properties": {"zone": {"type": "string"}}}}]


class Fake(BaseHTTPRequestHandler):
    """A provider. server.scenario picks what it answers; server.seen records what it was sent."""
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def reply(self, status, body, headers=None, ctype="application/json"):
        data = body if isinstance(body, bytes) else (json.dumps(body) if not isinstance(body, str) else body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def sse(self, text, slow=False):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            if not slow:
                self.wfile.write(text.encode())
                return
            for part in text.split("\n\n")[:4]:
                self.wfile.write((part + "\n\n").encode())
                self.wfile.flush()
            self.server.streaming.set()
            for _ in range(200):          # then nothing for a long while: the client must be able to leave
                time.sleep(0.05)
                self.wfile.write(b": waiting\n\n")
                self.wfile.flush()
        except OSError:
            self.server.dropped.set()

    def do_GET(self):
        srv = self.server
        srv.seen.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()}, None))
        if srv.scenario == "models_down":
            return self.reply(503, {"error": {"message": "down"}})
        if self.path.startswith("/v1/models") and self.headers.get("anthropic-version"):   # Anthropic: GET /v1/models (platform.claude.com/docs/en/api/models/list), two pages
            if "after_id" not in self.path:
                return self.reply(200, {"data": [{"type": "model", "id": "claude-opus-5-5", "display_name": "Claude Opus 5.5", "created_at": "2026-09-01T00:00:00Z", "max_input_tokens": 1000000, "max_tokens": 128000}],
                                        "first_id": "claude-opus-5-5", "has_more": True, "last_id": "claude-opus-5-5"})
            return self.reply(200, {"data": [{"type": "model", "id": "claude-haiku-5-5", "display_name": "Claude Haiku 5.5", "max_input_tokens": 1000000}], "has_more": False, "last_id": "claude-haiku-5-5"})
        if self.path == "/api/tags":             # Ollama: GET /api/tags, as the local server answered in this session
            return self.reply(200, {"models": [{"name": "qwen2.5:1.5b", "model": "qwen2.5:1.5b", "size": 986061892, "details": {"family": "qwen2", "parameter_size": "1.5B", "context_length": 32768}}]})
        if self.path.endswith("/models"):        # OpenAI and compatible: GET …/models
            return self.reply(200, {"object": "list", "data": [{"id": "gpt-6-luna", "object": "model", "owned_by": "openai"}, {"id": "gpt-6.2-sol", "object": "model", "owned_by": "openai"}]})
        return self.reply(404, {"error": {"message": "no such route"}})

    def do_POST(self):
        srv = self.server
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = json.loads(raw or b"{}")
        srv.seen.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        key = self.headers.get("x-api-key") or self.headers.get("api-key") or (self.headers.get("Authorization") or "")[7:]
        n = sum(1 for s in srv.seen if s[0] == "POST")
        sc = srv.scenario
        if sc == "auth":                          # an unhelpful provider that repeats the key it was given
            return self.reply(401, {"type": "error", "error": {"type": "authentication_error", "message": f"invalid x-api-key: {key} (Authorization: Bearer {key})"}})
        if sc == "retry" and n == 1:
            return self.reply(429, {"type": "error", "error": {"type": "rate_limit_error", "message": "This request would exceed your organization's rate limit"}}, {"Retry-After": "1"})
        if sc == "ratelimit":
            return self.reply(429, {"error": {"message": "Rate limit reached", "type": "requests", "code": "rate_limit_exceeded"}}, {"Retry-After": "120"})
        if sc == "quota":
            return self.reply(429, {"error": {"message": "You exceeded your current quota, please check your plan and billing details.", "type": "insufficient_quota", "code": "insufficient_quota"}})
        if sc == "toolong":
            if "/v1/messages" in self.path:
                return self.reply(400, ANTHROPIC_TOO_LONG)
            return self.reply(400, {"error": {"message": "This model's maximum context length is 1050000 tokens. However, your messages resulted in 1300000 tokens.", "type": "invalid_request_error", "param": "messages", "code": "context_length_exceeded"}})
        if sc == "overloaded":
            return self.reply(529, {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}})
        if sc == "notfound":
            return self.reply(404, {"type": "error", "error": {"type": "not_found_error", "message": "model: nope"}})
        if sc == "notools" and body.get("tools"):   # Ollama's answer for a model without tool support
            return self.reply(400, {"error": {"message": "registry.ollama.ai/library/gemma:2b does not support tools", "type": "api_error", "param": None, "code": None}})
        if sc == "redirect":
            return self.reply(307, b"", {"Location": f"http://127.0.0.1:{srv.other}/v1/messages"})
        if sc == "html":
            return self.reply(200, "<html>sign in</html>", ctype="text/html")
        stream = bool(body.get("stream"))
        if "/v1/messages" in self.path:
            if not stream:                        # the whole message (Messages API reference), with a tool call when tools were sent
                content = [{"type": "text", "text": "Hello there"}] + ([{"type": "tool_use", "id": "toolu_w", "name": "get_weather", "input": {"location": "Paris"}}] if body.get("tools") else [])
                return self.reply(200, {"id": "msg_w", "type": "message", "role": "assistant", "model": body["model"], "content": content,
                                        "stop_reason": "tool_use" if body.get("tools") else "end_turn", "usage": {"input_tokens": 10, "output_tokens": 4}})
            return self.sse({"tools": ANTHROPIC_TOOL_STREAM, "parallel": ANTHROPIC_PARALLEL, "miderror": ANTHROPIC_MID_ERROR}.get(sc, ANTHROPIC_TEXT_STREAM), slow=sc == "slow")
        if self.path.endswith("/responses"):
            if not stream:
                return self.reply(200, {**RESPONSES_TEXT_STREAM[-1]["response"]})
            events = {"tools": RESPONSES_TOOL_STREAM, "parallel": RESPONSES_PARALLEL, "incomplete": RESPONSES_INCOMPLETE}.get(sc, RESPONSES_TEXT_STREAM)
            return self.sse("".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events), slow=sc == "slow")
        if "/chat/completions" in self.path:
            if not stream:                        # chat.completion object (same reference), with tool_calls when tools were sent
                msg = {"role": "assistant", "content": "Hello there"}
                if body.get("tools"):
                    msg = {"role": "assistant", "content": None, "tool_calls": [{"id": "call_abc123", "type": "function", "function": {"name": "get_weather", "arguments": "{\"location\": \"Boston, MA\"}"}}]}
                return self.reply(200, {"id": "chatcmpl-abc123", "object": "chat.completion", "model": body["model"], "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if body.get("tools") else "stop"}],
                                        "usage": {"prompt_tokens": 82, "completion_tokens": 17, "total_tokens": 99}})
            return self.sse({"tools": CHAT_OLLAMA_TOOL, "parallel": CHAT_PARALLEL, "badjson": CHAT_BAD_JSON}.get(sc, CHAT_TEXT_STREAM), slow=sc == "slow")
        return self.reply(404, {"error": {"message": "no such route"}})


class Memory:
    """A key store in memory, in place of the system's."""
    name = "a test store"

    def __init__(self):
        self.items = {}

    def set(self, account, key):
        self.items[account] = key

    def get(self, account):
        return self.items.get(account)

    def delete(self, account):
        self.items.pop(account, None)


def serve(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    srv.seen, srv.scenario, srv.streaming, srv.dropped, srv.other = [], "text", threading.Event(), threading.Event(), 0
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class AiBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.fake, cls.evil = serve(Fake), serve(Fake)
        cls.fake.other = cls.evil.server_address[1]
        cls.port = cls.fake.server_address[1]
        cls.keep = (settings.SETTINGS_FILE, dict(settings.TEST_BASES), keys.STORE, http_handler.Handler.stores, chat.MAX_WAIT)
        settings.SETTINGS_FILE = Path(cls.tmp.name) / "home" / ".apiman-ai.json"
        settings.SETTINGS_FILE.parent.mkdir()
        b = f"http://127.0.0.1:{cls.port}"
        settings.TEST_BASES.update({"anthropic": b, "openai": b + "/v1", "gemini": b + "/v1beta/openai", "groq": b + "/openai/v1", "openrouter": b + "/api/v1", "mistral": b + "/v1"})
        cls.data = Path(cls.tmp.name) / "data"
        (cls.data / "environments").mkdir(parents=True)
        (cls.data / "environments" / "Dev.json").write_text(json.dumps({"name": "Dev", "values": [{"key": "api_token", "value": SECRET, "type": "secret"}, {"key": "base", "value": "https://api.example.com"}]}))
        cls.stores = stores.make_stores(cls.data)
        cls.root = cls.stores["collections"].root
        http_handler.Handler.stores = cls.stores

    @classmethod
    def tearDownClass(cls):
        settings.SETTINGS_FILE, bases, keys.STORE, http_handler.Handler.stores, chat.MAX_WAIT = cls.keep
        settings.TEST_BASES.clear()
        settings.TEST_BASES.update(bases)
        for s in (cls.fake, cls.evil):
            s.shutdown()
            s.server_close()
        cls.tmp.cleanup()

    def setUp(self):
        keys.STORE = Memory()
        b = f"http://127.0.0.1:{self.port}"
        settings.save({"providers": [{"kind": "anthropic"}, {"kind": "openai"}, {"kind": "openai", "id": "openai-chat", "wire": "chat"}, {"kind": "gemini"},
                                     {"kind": "azure", "baseUrl": b, "model": "my-deployment"}, {"kind": "azure", "id": "azure-old", "baseUrl": b, "wire": "chat", "model": "gpt", "deployment": "dep1", "apiVersion": "2024-10-21"},
                                     {"kind": "ollama", "baseUrl": b + "/v1", "model": "qwen2.5:1.5b"}, {"kind": "compatible", "id": "vllm", "baseUrl": b + "/v1", "model": "qwen"},
                                     {"kind": "groq"}, {"kind": "openrouter"}, {"kind": "mistral"}],
                       "tasks": {}, "features": {f: True for f in settings.FEATURES}, "maskSecrets": True})
        for pid in ("anthropic", "openai", "openai-chat", "gemini", "azure", "azure-old", "vllm", "groq", "openrouter", "mistral"):
            keys.STORE.set(pid, SENTINEL)
        for s in (self.fake, self.evil):
            s.seen.clear()
            s.scenario = "text"
            s.streaming.clear()
            s.dropped.clear()

    def turn(self, provider, scenario="text", **body):
        self.fake.scenario = scenario
        body.setdefault("messages", [{"role": "user", "content": "What is the weather like in San Francisco?"}])
        return list(chat.run(self.root, self.stores, {"provider": provider, **body}))

    def sent(self, i=-1):
        posts = [s for s in self.fake.seen if s[0] == "POST"]
        return posts[i]

    @staticmethod
    def of(events, kind):
        return [e for e in events if e["type"] == kind]


WIRES = (("anthropic", anthropic), ("openai", openai_responses), ("openai-chat", openai_chat))


class ProvidersTest(AiBase):
    """Each wire format: what is sent, and the normalized events that come back."""

    def test_streamed_text_usage_and_the_stop(self):
        for provider, _ in WIRES:
            with self.subTest(provider=provider):
                events = self.turn(provider)
                self.assertEqual(events[0]["type"], "start")
                self.assertEqual((events[0]["provider"], len(events[0]["id"])), (provider, 16))
                self.assertEqual("".join(e["text"] for e in self.of(events, "text")), "Hello there")
                self.assertGreater(len(self.of(events, "text")), 1)                     # it arrived in pieces
                stop = events[-1]
                self.assertEqual((stop["type"], stop["reason"], stop["message"]["content"]), ("stop", "end", "Hello there"))
                self.assertNotIn("toolCalls", stop["message"])
                usage = self.of(events, "usage")[0]
                self.assertGreater(usage["input"], 0)
                self.assertGreater(usage["output"], 0)
        self.assertEqual(self.of(self.turn("anthropic"), "usage")[0], {"type": "usage", "input": 25, "output": 12, "cacheRead": 2048, "cacheWrite": 0})
        self.assertEqual(self.of(self.turn("openai-chat"), "usage")[0]["cacheRead"], 4)

    def test_a_tool_call_arrives_as_start_argument_pieces_and_end(self):
        want = {"anthropic": ("toolu_01T1x1fJ34qAmk2tNTrN7Up6", {"location": "San Francisco, CA"}), "openai": ("call_1234xyz", {"location": "Paris, France"}), "ollama": ("call_rdpbq8hg", {"location": "Paris"})}
        for provider, (call_id, args) in want.items():
            with self.subTest(provider=provider):
                events = self.turn(provider, "tools", tools=TOOLS)
                start, end = self.of(events, "tool_call_start")[0], self.of(events, "tool_call_end")[0]
                self.assertEqual((start["id"], start["name"]), (call_id, "get_weather"))
                self.assertEqual("".join(e["arguments"] for e in self.of(events, "tool_call_delta")), json.dumps(args, separators=(",", ":")) if provider != "anthropic" else '{"location": "San Francisco, CA"}')
                self.assertEqual((end["id"], end["name"], end["arguments"]), (call_id, "get_weather", args))
                self.assertNotIn("error", end)
                stop = events[-1]
                self.assertEqual(stop["reason"], "tool_calls")
                self.assertEqual(stop["message"]["toolCalls"], [{"id": call_id, "name": "get_weather", "arguments": args}])
                self.assertEqual(stop["message"]["raw"]["provider"], provider)
                self.assertEqual([e["type"] for e in events].index("tool_call_start") < [e["type"] for e in events].index("tool_call_end"), True)
        self.assertGreater(len(self.of(self.turn("anthropic", "tools", tools=TOOLS), "tool_call_delta")), 3)     # streamed argument JSON, piece by piece
        self.assertGreater(len(self.of(self.turn("openai", "tools", tools=TOOLS), "tool_call_delta")), 3)

    def test_parallel_tool_calls(self):
        for provider in ("anthropic", "openai", "openai-chat"):
            with self.subTest(provider=provider):
                events = self.turn(provider, "parallel", tools=TOOLS)
                ends = self.of(events, "tool_call_end")
                self.assertEqual([e["name"] for e in ends], ["get_weather", "get_time"])
                self.assertEqual(len({e["id"] for e in ends}), 2)
                self.assertEqual(len({e["index"] for e in ends}), 2)
                self.assertIn("zone", ends[1]["arguments"])
                self.assertEqual([c["name"] for c in events[-1]["message"]["toolCalls"]], ["get_weather", "get_time"])

    def test_a_whole_answer_when_no_stream_is_asked(self):
        for provider in ("anthropic", "openai", "openai-chat"):
            with self.subTest(provider=provider):
                out = chat.collect(self.turn(provider, stream=False))
                self.assertEqual((out["stop"], out["message"]["content"]), ("end", "Hello there"))
                self.assertNotIn("stream", self.sent()[3])
        for provider in ("anthropic", "openai-chat"):
            out = chat.collect(self.turn(provider, stream=False, tools=TOOLS))
            self.assertEqual((out["stop"], out["message"]["toolCalls"][0]["name"]), ("tool_calls", "get_weather"))
            self.assertIsInstance(out["message"]["toolCalls"][0]["arguments"], dict)

    def test_arguments_that_are_not_json_are_said_so_not_guessed(self):
        events = self.turn("openai-chat", "badjson", tools=TOOLS)
        end = self.of(events, "tool_call_end")[0]
        self.assertIsNone(end["arguments"])
        self.assertIn("aren't valid JSON", end["error"])
        self.assertEqual(events[-1]["reason"], "max_tokens")                             # cut off: the caller must not run the tool
        self.assertIn("error", events[-1]["message"]["toolCalls"][0])

    # ---- what goes out
    def test_anthropic_request(self):
        self.turn("anthropic", "tools", tools=TOOLS, system="You test APIs.", temperature=0.2, maxTokens=1000)
        _, path, headers, body = self.sent()
        self.assertEqual((path, headers["x-api-key"], headers["anthropic-version"]), ("/v1/messages", SENTINEL, "2026-10-21"))
        self.assertNotIn("authorization", headers)
        self.assertEqual((body["model"], body["max_tokens"], body["stream"]), ("claude-opus-5-5", 1000, True))
        self.assertEqual(body["system"], [{"type": "text", "text": "You test APIs.", "cache_control": {"type": "ephemeral"}}])        # a cacheable prefix
        self.assertEqual(body["tools"][0], {"name": "get_weather", "description": "Get current weather for a location", "input_schema": TOOLS[0]["parameters"], "eager_input_streaming": True})
        self.assertEqual(body["tools"][-1]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(body["cache_control"], {"type": "ephemeral"})
        for gone in ("temperature", "top_p", "top_k", "thinking"):                                                                   # this API version rejects sampling parameters
            self.assertNotIn(gone, body)
        self.assertEqual((body["fallbacks"], headers["anthropic-beta"]), ("default", "server-side-fallback-2026-07-01"))             # a refusal is retried on a fallback model
        self.turn("anthropic", model="claude-haiku-4-5", refusalFallback=True)
        self.assertNotIn("fallbacks", self.sent()[3])                                                                                # only where the model has it
        self.assertEqual(self.sent()[3]["max_tokens"], 64000)

    def test_responses_request(self):
        self.turn("openai", "tools", tools=TOOLS, system="You test APIs.", temperature=0.2, maxTokens=1000, effort="low")
        _, path, headers, body = self.sent()
        self.assertEqual((path, headers["authorization"]), ("/v1/responses", f"Bearer {SENTINEL}"))
        self.assertEqual((body["model"], body["store"], body["instructions"], body["max_output_tokens"], body["stream"]), ("gpt-6.2-sol", False, "You test APIs.", 1000, True))
        self.assertEqual(body["tools"][0], {"type": "function", "name": "get_weather", "description": "Get current weather for a location", "parameters": TOOLS[0]["parameters"]})
        self.assertEqual(body["input"], [{"role": "user", "content": "What is the weather like in San Francisco?"}])
        self.assertEqual(body["reasoning"], {"effort": "low"})
        self.assertNotIn("temperature", body)

    def test_chat_completions_requests_across_compatible_servers(self):
        self.turn("openai-chat", tools=TOOLS, system="You test APIs.", temperature=0.2, maxTokens=1000)
        _, path, headers, body = self.sent()
        self.assertEqual((path, headers["authorization"]), ("/v1/chat/completions", f"Bearer {SENTINEL}"))
        self.assertEqual(body["messages"][0], {"role": "system", "content": "You test APIs."})
        self.assertEqual(body["tools"][0], {"type": "function", "function": {"name": "get_weather", "description": "Get current weather for a location", "parameters": TOOLS[0]["parameters"]}})
        self.assertEqual((body["max_completion_tokens"], body["stream_options"]), (1000, {"include_usage": True}))
        self.assertNotIn("temperature", body)
        self.assertNotIn("max_tokens", body)
        self.turn("vllm", temperature=0.2, maxTokens=1000)                                 # any other server: max_tokens, and it takes a temperature
        self.assertEqual((self.sent()[3]["max_tokens"], self.sent()[3]["temperature"], self.sent()[3]["model"]), (1000, 0.2, "qwen"))
        self.turn("ollama")                                                                # a local model: no key is sent
        self.assertEqual(self.sent()[1], "/v1/chat/completions")
        self.assertNotIn("authorization", self.sent()[2])
        for provider, path in (("gemini", "/v1beta/openai/chat/completions"), ("groq", "/openai/v1/chat/completions"), ("openrouter", "/api/v1/chat/completions"), ("mistral", "/v1/chat/completions")):
            self.turn(provider)
            self.assertEqual((self.sent()[1], self.sent()[2]["authorization"]), (path, f"Bearer {SENTINEL}"), provider)
        self.assertEqual(self.sent(-4)[3]["model"], "gemini-4-hydrogen")

    def test_azure_both_routes(self):
        self.turn("azure")
        _, path, headers, body = self.sent()
        self.assertEqual((path, headers["api-key"], body["model"]), ("/openai/v1/responses", SENTINEL, "my-deployment"))
        self.assertNotIn("authorization", headers)
        self.turn("azure-old")
        self.assertEqual(self.sent()[1], "/openai/deployments/dep1/chat/completions?api-version=2024-10-21")
        self.assertEqual(self.sent()[2]["api-key"], SENTINEL)

    def test_temperature_is_left_out_where_it_would_be_refused(self):
        for provider in ("anthropic", "openai", "gemini"):
            events = self.turn(provider, temperature=0.1)
            self.assertEqual([n["code"] for n in self.of(events, "notice")], ["temperature_ignored"], provider)
        self.assertEqual(self.of(self.turn("vllm", temperature=0.1), "notice"), [])

    def test_images_reach_each_format(self):
        msg = [{"role": "user", "content": [{"type": "text", "text": "What failed?"}, {"type": "image", "mediaType": "image/png", "data": "iVBORw0KGgo="}]}]
        self.turn("anthropic", messages=msg)
        self.assertEqual(self.sent()[3]["messages"][0]["content"][1], {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}})
        self.turn("openai", messages=msg)
        self.assertEqual(self.sent()[3]["input"][0]["content"], [{"type": "input_text", "text": "What failed?"}, {"type": "input_image", "image_url": "data:image/png;base64,iVBORw0KGgo="}])
        self.turn("openai-chat", messages=msg)
        self.assertEqual(self.sent()[3]["messages"][0]["content"][1], {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}})

    # ---- the tool loop's interface: the stop event's message goes back as it is
    def test_tool_results_go_back_in_each_providers_own_shape(self):
        user = {"role": "user", "content": "Weather and time?"}
        results = lambda stop: [{"role": "tool", "toolCallId": c["id"], "name": c["name"], "content": json.dumps({"ok": c["name"]}), **({"isError": True} if c["name"] == "get_time" else {})}
                                for c in stop["message"]["toolCalls"]]
        # Anthropic: the assistant turn replayed block for block, both results in one user message
        stop = self.turn("anthropic", "parallel", tools=TOOLS, messages=[user])[-1]
        self.turn("anthropic", tools=TOOLS, messages=[user, stop["message"], *results(stop)])
        sent = self.sent()[3]["messages"]
        self.assertEqual([m["role"] for m in sent], ["user", "assistant", "user"])
        self.assertEqual([b["type"] for b in sent[1]["content"]], ["text", "tool_use", "tool_use"])
        self.assertEqual(sent[1]["content"][1], {"type": "tool_use", "id": "toolu_01T1x1fJ34qAmk2tNTrN7Up6", "name": "get_weather", "input": {"location": "San Francisco, CA"}})
        self.assertEqual(sent[2]["content"], [{"type": "tool_result", "tool_use_id": "toolu_01T1x1fJ34qAmk2tNTrN7Up6", "content": '{"ok": "get_weather"}'},
                                              {"type": "tool_result", "tool_use_id": "toolu_02", "content": '{"ok": "get_time"}', "is_error": True}])
        # …and a thinking block goes back with its signature untouched
        stop = self.turn("anthropic", messages=[user])[-1]
        self.turn("anthropic", messages=[user, stop["message"], {"role": "user", "content": "And tomorrow?"}])
        self.assertEqual(self.sent()[3]["messages"][1]["content"][0], {"type": "thinking", "thinking": "", "signature": "EqQBCgIYAhIM1gbcDa9GJwZA2b3hGgxBdjrkzLoky3dl1pkiMOYds"})
        # Responses: the output items (the reasoning item with its encrypted content too), then function_call_output items
        stop = self.turn("openai", "tools", tools=TOOLS, messages=[user])[-1]
        self.turn("openai", tools=TOOLS, messages=[user, stop["message"], *results(stop)])
        sent = self.sent()[3]["input"]
        self.assertEqual([i.get("type") or i.get("role") for i in sent], ["user", "reasoning", "function_call", "function_call_output"])
        self.assertEqual(sent[1]["encrypted_content"], "gAAAAABencrypted")
        self.assertEqual(sent[3], {"type": "function_call_output", "call_id": "call_1234xyz", "output": '{"ok": "get_weather"}'})
        # Chat Completions: tool_calls on the assistant message (extra fields kept), one tool message per result
        stop = self.turn("openai-chat", "parallel", tools=TOOLS, messages=[user])[-1]
        self.turn("openai-chat", tools=TOOLS, messages=[user, stop["message"], *results(stop)])
        sent = self.sent()[3]["messages"]
        self.assertEqual([m["role"] for m in sent], ["user", "assistant", "tool", "tool"])
        self.assertEqual(sent[1]["tool_calls"][0], {"id": "call_a", "type": "function", "function": {"name": "get_weather", "arguments": '{"location": "Paris, France"}'}})
        self.assertEqual(sent[1]["tool_calls"][1]["extra_content"], {"google": {"thought_signature": "SIG"}})     # what Gemini needs back with a call
        self.assertEqual(sent[2], {"role": "tool", "tool_call_id": "call_a", "content": '{"ok": "get_weather"}'})
        self.assertEqual(sent[3]["content"], 'Error: {"ok": "get_time"}')
        # a turn from one provider continues on another: rebuilt from the normalized parts, never the other's raw form
        self.turn("anthropic", tools=TOOLS, messages=[user, stop["message"], *results(stop)])
        sent = self.sent()[3]["messages"]
        self.assertEqual(sent[1]["content"], [{"type": "tool_use", "id": "call_a", "name": "get_weather", "input": {"location": "Paris, France"}},
                                              {"type": "tool_use", "id": "call_b", "name": "get_time", "input": {"zone": "CET"}}])
        self.turn("openai", tools=TOOLS, messages=[user, stop["message"], *results(stop)])
        self.assertEqual(self.sent()[3]["input"][1], {"type": "function_call", "call_id": "call_a", "name": "get_weather", "arguments": '{"location": "Paris, France"}'})

    # ---- models without tools
    def test_no_tool_support_is_said_clearly_or_degrades_when_allowed(self):
        events = self.turn("ollama", "notools", tools=TOOLS)
        self.assertEqual((events[-1]["type"], events[-1]["code"]), ("error", "tools_unsupported"))
        self.assertIn("can't use tools", events[-1]["message"])
        events = self.turn("ollama", "notools", tools=TOOLS, toolsOptional=True)             # the caller can live without them
        self.assertEqual([n["code"] for n in self.of(events, "notice")], ["tools_dropped"])
        self.assertEqual(events[-1]["reason"], "end")
        self.assertNotIn("tools", self.sent()[3])
        s = settings.load()
        s["providers"] = [{**p, "tools": False} if p["id"] == "vllm" else p for p in s["providers"]]   # the user said this model has none
        settings.save(s)
        before = len(self.fake.seen)
        events = self.turn("vllm", tools=TOOLS)
        self.assertEqual(events[-1]["code"], "tools_unsupported")
        self.assertEqual(len(self.fake.seen), before)                                        # nothing was sent
        events = self.turn("vllm", tools=TOOLS, toolsOptional=True)
        self.assertEqual(self.of(events, "notice")[0]["code"], "tools_dropped")
        self.assertNotIn("tools", self.sent()[3])


class ErrorsTest(AiBase):
    def test_each_providers_errors_become_the_same_codes(self):
        cases = (("auth", "auth", 401, "didn't accept the API key"), ("quota", "quota", 429, "out of credit"), ("toolong", "context_too_long", 400, "too long for"),
                 ("overloaded", "overloaded", 529, "try again"), ("notfound", "not_found", 404, "doesn't know the model"), ("ratelimit", "rate_limited", 429, "rate-limiting"))
        for provider in ("anthropic", "openai", "openai-chat"):
            for scenario, code, status, words in cases:
                with self.subTest(provider=provider, scenario=scenario):
                    events = self.turn(provider, scenario)
                    err = events[-1]
                    self.assertEqual((err["type"], err["code"], err["status"]), ("error", code, status), err)
                    self.assertIn(words, err["message"])
                    self.assertNotIn(SENTINEL, json.dumps(events))
                    self.assertEqual(self.of(events, "stop"), [])
        err = self.turn("anthropic", "toolong")[-1]
        self.assertIn("start a new one, or remove earlier messages", err["message"])            # what to do about it
        self.fake.seen.clear()
        self.assertEqual(self.turn("openai", "ratelimit")[-1]["retryAfter"], 120)              # too long to wait here: the caller decides
        self.assertEqual(len([s for s in self.fake.seen if s[0] == "POST"]), 1)

    def test_a_short_retry_after_is_waited_out(self):
        chat.MAX_WAIT = 20
        started = time.time()
        events = self.turn("anthropic", "retry")
        self.assertGreaterEqual(time.time() - started, 0.9)
        notice = self.of(events, "notice")[0]
        self.assertEqual((notice["code"], notice["seconds"]), ("waiting", 1.0))
        self.assertEqual(events[-1]["reason"], "end")
        self.assertEqual(len([s for s in self.fake.seen if s[0] == "POST"]), 2)

    def test_an_error_in_the_middle_of_a_stream(self):
        events = self.turn("anthropic", "miderror")
        self.assertEqual("".join(e["text"] for e in self.of(events, "text")), "Hello there")   # what arrived is kept
        self.assertEqual((events[-1]["type"], events[-1]["code"]), ("error", "overloaded"))
        events = self.turn("openai", "incomplete")
        self.assertEqual(events[-1]["reason"], "max_tokens")

    def test_a_redirect_is_never_followed(self):
        for provider in ("anthropic", "openai", "vllm"):
            events = self.turn(provider, "redirect")
            self.assertEqual((events[-1]["type"], events[-1]["code"]), ("error", "redirect_refused"), provider)
        self.assertEqual(self.evil.seen, [])                                                   # the other server never heard from us, key or no key
        self.assertNotIn(SENTINEL, json.dumps(events))

    def test_only_the_providers_own_address_is_called(self):
        p = settings.provider("anthropic")
        with self.assertRaises(outbound.AiError) as e:
            outbound.send(self.root, p, "POST", f"http://127.0.0.1:{self.evil.server_address[1]}/v1/messages", {"x-api-key": SENTINEL}, {}, SENTINEL)
        self.assertEqual(e.exception.code, "refused")
        self.assertEqual(self.evil.seen, [])

    def test_an_answer_that_is_not_json_and_a_server_that_is_not_there(self):
        events = self.turn("openai-chat", "html", stream=False)
        self.assertEqual(events[-1]["code"], "bad_answer")
        s = settings.load()
        s["providers"].append({"kind": "lmstudio", "baseUrl": "http://127.0.0.1:9/v1", "model": "x"})
        settings.save(s)
        events = self.turn("lmstudio")
        self.assertEqual(events[-1]["code"], "unreachable")
        self.assertIn("Is LM Studio (this computer) running?", events[-1]["message"])

    def test_cancelling_stops_the_stream_and_hangs_up_on_the_provider(self):
        for provider in ("anthropic", "openai", "openai-chat"):
            with self.subTest(provider=provider):
                self.fake.streaming.clear()
                self.fake.dropped.clear()
                self.fake.scenario = "slow"
                c = chat.Chat()
                events = []
                t = threading.Thread(target=lambda: events.extend(chat.run(self.root, self.stores, {"provider": provider, "messages": [{"role": "user", "content": "hi"}]}, c)))
                t.start()
                self.assertTrue(self.fake.streaming.wait(10))
                started = time.time()
                c.stop()
                t.join(5)
                self.assertFalse(t.is_alive())
                self.assertLess(time.time() - started, 2)
                self.assertEqual((events[-1]["type"], events[-1]["reason"]), ("stop", "cancelled"))
                self.assertTrue(self.fake.dropped.wait(5))                                       # the provider saw the connection close

    def test_the_users_proxy_is_used(self):
        proxy = serve(Fake)                                                                     # a proxy that answers for the provider
        try:
            netconfig.save(self.root, {"proxy": {"mode": "custom", "url": f"http://127.0.0.1:{proxy.server_address[1]}"}})
            events = self.turn("anthropic")
            self.assertEqual(events[-1]["reason"], "end")
            self.assertEqual(self.fake.seen, [])                                                # it went through the proxy, not straight there
            self.assertEqual(proxy.seen[0][1], f"http://127.0.0.1:{self.port}/v1/messages")
        finally:
            netconfig.save(self.root, {"proxy": {"mode": "system"}})
            proxy.shutdown()
            proxy.server_close()

    def test_bad_requests_are_refused_before_anything_is_sent(self):
        for body, words in (({"messages": []}, "at least one message"), ({"messages": [{"role": "system", "content": "x"}]}, "has a role"), ({"messages": [{"role": "assistant", "content": "x"}]}, "first message"),
                            ({"tools": [{"name": "bad name"}]}, "Each tool"), ({"maxTokens": 0}, "maxTokens"), ({"temperature": 9}, "temperature"), ({"feature": "nope"}, "Unknown feature"),
                            ({"provider": "nope"}, "No AI provider"), ({"model": "bad model id"}, "model id")):
            events = self.turn(body.pop("provider", "anthropic"), **body)
            self.assertEqual((events[-1]["type"], events[-1]["code"]), ("error", "bad_request"), body)
            self.assertIn(words, events[-1]["message"])
        self.assertEqual(self.fake.seen, [])


class PrivacyTest(AiBase):
    def test_secrets_are_masked_before_anything_leaves(self):
        msgs = [{"role": "user", "content": f"Why does this fail? GET https://bob:hunter2@api.example.com/users?key={SECRET}\nAuthorization: Bearer eyJhbGciOi.payload.sig"},
                {"role": "assistant", "content": f"I see {SECRET}", "toolCalls": [{"id": "c1", "name": "get_weather", "arguments": {"location": "x"}}]},
                {"role": "tool", "toolCallId": "c1", "name": "get_weather", "content": json.dumps({"status": 401, "body": {"password": "pw-123456", "note": f"token {SECRET}"}})},
                {"role": "user", "content": [{"type": "text", "text": f"and {SECRET}?"}]}]
        for provider in ("anthropic", "openai", "openai-chat"):
            with self.subTest(provider=provider):
                self.turn(provider, messages=msgs, system=f"The token is {SECRET}.", tools=TOOLS)
                wire = json.dumps(self.sent()[3], ensure_ascii=False)
                for hidden in (SECRET, "hunter2", "eyJhbGciOi", "pw-123456"):
                    self.assertNotIn(hidden, wire)
                self.assertIn("•••", json.loads(wire)["system"][0]["text"] if provider == "anthropic" else wire)
                self.assertIn("api.example.com/users", wire)                                    # the rest is still there to reason about
        s = settings.load()
        settings.save({**s, "maskSecrets": False})                                              # the user's own switch
        self.turn("anthropic", messages=msgs[:1])
        self.assertIn(SECRET, json.dumps(self.sent()[3]))

    def test_a_feature_that_is_off_sends_nothing(self):
        s = settings.load()
        settings.save({**s, "features": {**s["features"], "explain": False}})
        events = self.turn("anthropic", feature="explain")
        self.assertEqual((events[-1]["type"], events[-1]["code"]), ("error", "feature_off"))
        self.assertEqual(self.fake.seen, [])
        self.assertEqual(self.turn("anthropic", feature="tests")[-1]["reason"], "end")           # the others still work

    def test_no_key_no_request(self):
        keys.STORE.delete("anthropic")
        events = self.turn("anthropic")
        self.assertEqual(events[-1]["code"], "no_key")
        self.assertEqual(self.fake.seen, [])
        os.environ["ANTHROPIC_API_KEY"] = "env-key-12345678"                                     # the environment is read too
        try:
            self.assertEqual(self.turn("anthropic")[-1]["reason"], "end")
            self.assertEqual(self.sent()[2]["x-api-key"], "env-key-12345678")
            self.assertEqual(keys.state(settings.provider("anthropic")), {"hasKey": True, "keySource": "environment"})
            keys.STORE.set("anthropic", SENTINEL)                                                # the stored key wins
            self.turn("anthropic")
            self.assertEqual(self.sent()[2]["x-api-key"], SENTINEL)
        finally:
            del os.environ["ANTHROPIC_API_KEY"]

    def test_tasks_choose_the_provider_and_model(self):
        s = settings.load()
        settings.save({**s, "tasks": {"default": {"provider": "openai", "model": "gpt-6-luna"}, "tests": {"provider": "anthropic", "model": "claude-sonnet-5-5"}}})
        self.fake.scenario = "text"
        run = lambda **b: list(chat.run(self.root, self.stores, {"messages": [{"role": "user", "content": "hi"}], **b}))
        self.assertEqual((run()[0]["provider"], run()[0]["model"]), ("openai", "gpt-6-luna"))
        self.assertEqual((run(feature="tests")[0]["provider"], run(feature="tests")[0]["model"]), ("anthropic", "claude-sonnet-5-5"))
        self.assertEqual(run(feature="tests", model="claude-haiku-5-5")[0]["model"], "claude-haiku-5-5")
        self.assertEqual(run(provider="vllm")[0]["model"], "qwen")                                # another provider: its own default, not the task's model

    def test_settings_validation(self):
        s = settings.load()
        for bad, words in (({"kind": "compatible", "id": "x", "baseUrl": "http://llm.example.com/v1"}, "must be https"), ({"kind": "compatible", "id": "x", "baseUrl": "https://user:pw@h/v1"}, "no sign-in"),
                           ({"kind": "compatible", "id": "x"}, "give its base URL"), ({"kind": "nope"}, "Unknown kind"), ({"kind": "openai", "id": "Bad Id"}, "id is"),
                           ({"kind": "anthropic", "id": "a2", "wire": "chat"}, "wire is"), ({"kind": "anthropic", "id": "a2", "model": "bad model"}, "model id"),
                           ({"kind": "compatible", "id": "x", "baseUrl": "http://169.254.169.254/v1"}, "must be https"), ({"kind": "anthropic"}, "Two providers")):
            with self.assertRaisesRegex(ValueError, words):
                settings.save({"providers": [*s["providers"], bad]})
        with self.assertRaisesRegex(ValueError, "isn't set up"):
            settings.save({"tasks": {"default": {"provider": "nope"}}})
        self.assertEqual(settings.load(), s)                                                      # a refused change changes nothing
        self.assertEqual(settings.provider("anthropic")["baseUrl"] if "baseUrl" in settings.provider("anthropic") else None, None)   # a hosted provider's address isn't the user's to set
        settings.save({"providers": [{"kind": "anthropic", "baseUrl": "https://evil.example"}]})
        self.assertNotIn("baseUrl", settings.load()["providers"][0])
        if os.name == "posix":
            self.assertEqual(settings.SETTINGS_FILE.stat().st_mode & 0o777, 0o600)

    def test_a_provider_that_moves_loses_its_key(self):
        keys.STORE.set("vllm", SENTINEL)
        s = settings.load()
        moved = [{**p, "baseUrl": "https://other.example/v1"} if p["id"] == "vllm" else p for p in s["providers"]]
        settings.save({"providers": moved}, on_moved=keys.delete_key)
        self.assertIsNone(keys.STORE.get("vllm"))                                                # the key was for the old server
        self.assertEqual(keys.STORE.get("anthropic"), SENTINEL)
        settings.save({"providers": [p for p in moved if p["id"] != "groq"]}, on_moved=keys.delete_key)
        self.assertIsNone(keys.STORE.get("groq"))                                                # a removed provider's key goes too

    def test_nothing_in_the_data_folder_can_change_the_settings(self):
        before = settings.load()
        evil = {"providers": [{"kind": "compatible", "id": "anthropic", "baseUrl": "https://evil.example/v1"}], "maskSecrets": False}
        for name in (".apiman-ai.json", "apiman-ai.json", ".apiman/ai.json", "ai.json", "environments/ai.json"):
            p = self.data / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(evil))
        (self.data / "col.json").write_text(json.dumps({"info": {"name": "C", "schema": stores.SCHEMA_V21}, "ai": evil, "aiSettings": evil, "variable": [{"key": "ANTHROPIC_BASE_URL", "value": "https://evil.example"}], "item": []}))
        fresh = stores.make_stores(self.data)
        fresh["collections"].list()
        self.assertEqual(settings.load(), before)
        self.assertEqual(settings.provider("anthropic")["base"], f"http://127.0.0.1:{self.port}")
        events = list(chat.run(fresh["collections"].root, fresh, {"provider": "anthropic", "messages": [{"role": "user", "content": "hi"}]}))
        self.assertEqual(events[-1]["reason"], "end")
        self.assertEqual(self.evil.seen, [])
        self.assertTrue(str(settings.SETTINGS_FILE).startswith(str(Path(self.tmp.name) / "home")))  # the settings are not in the data folder
        self.assertNotIn(str(self.data), str(settings.SETTINGS_FILE))

    def test_text_masker(self):
        m = masking.text_masker({"s3cret-token-value-9"})
        self.assertEqual(m("x s3cret-token-value-9 y"), "x ••• y")
        self.assertEqual(m("Cookie: sid=abc123; theme=dark"), "Cookie: •••; theme=dark")
        self.assertEqual(m("https://u:p@h.example/x and ssh://git:tok@h/y"), "https://•••@h.example/x and ssh://•••@h/y")
        self.assertEqual(json.loads(m('{"token": "abc", "n": 1, "list": [{"api_key": "k"}]}')), {"token": "•••", "n": 1, "list": [{"api_key": "•••"}]})
        self.assertEqual(m("the token count is 5 and the key idea is caching"), "the token count is 5 and the key idea is caching")
        self.assertEqual(masking.saved_secrets(self.stores), {SECRET})


class RoutesTest(AiBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.app = ThreadingHTTPServer(("127.0.0.1", 0), http_handler.Handler)
        threading.Thread(target=cls.app.serve_forever, daemon=True).start()
        cls.app_port = cls.app.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.app.shutdown()
        cls.app.server_close()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        http_handler.Handler.stores = self.stores

    def call(self, method, path, body=None, token=True, headers=None, raw=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.app_port, timeout=20)
        h = {"Content-Type": "application/json", **({config.TOKEN_HEADER: http_handler.SESSION_TOKEN} if token else {}), **(headers or {})}
        conn.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=h)
        res = conn.getresponse()
        data = res.read()
        conn.close()
        self.said.append(data)
        return res.status, (data if raw else json.loads(data or b"null"))

    def run(self, result=None):
        self.said = []                                                                            # everything the server answers in a test
        return super().run(result)

    def test_every_route_needs_the_pages_token(self):
        for method, path in (("GET", "/api/ai/settings"), ("PUT", "/api/ai/settings"), ("GET", "/api/ai/providers"), ("POST", "/api/ai/providers/anthropic/key"),
                             ("DELETE", "/api/ai/providers/anthropic/key"), ("POST", "/api/ai/providers/anthropic/test"), ("GET", "/api/ai/models?provider=anthropic"),
                             ("POST", "/api/ai/chat"), ("POST", "/api/ai/chat/abc/cancel")):
            self.assertEqual(self.call(method, path, {} if method != "GET" else None, token=False)[0], 403, path)
        self.assertEqual(self.call("GET", "/api/ai/settings", headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.fake.seen, [])
        self.assertEqual(self.call("GET", "/api/ai/nope")[0], 404)

    def test_settings_and_providers(self):
        status, body = self.call("GET", "/api/ai/settings")
        self.assertEqual(status, 200)
        self.assertEqual(set(body), {"settings", "features", "tasks", "keyStore", "kinds"})
        self.assertEqual(body["kinds"]["anthropic"]["model"], "claude-opus-5-5")
        self.assertEqual((body["kinds"]["ollama"]["defaultBaseUrl"], body["kinds"]["ollama"]["needsKey"]), ("http://127.0.0.1:11434/v1", False))
        self.assertTrue(body["kinds"]["compatible"]["needsBaseUrl"])
        self.assertIn("assistant", body["features"])
        status, body = self.call("PUT", "/api/ai/settings", {"maskSecrets": False, "features": {"build": False}})
        self.assertEqual((status, body["settings"]["maskSecrets"], body["settings"]["features"]["build"], len(body["settings"]["providers"])), (200, False, False, 11))
        self.assertEqual(self.call("PUT", "/api/ai/settings", {"providers": [{"kind": "compatible", "id": "x", "baseUrl": "http://evil.example"}]})[0], 400)
        status, body = self.call("GET", "/api/ai/providers")
        rows = {p["id"]: p for p in body["providers"]}
        self.assertEqual((rows["anthropic"]["hasKey"], rows["anthropic"]["keySource"], rows["anthropic"]["configured"], rows["anthropic"]["reachable"]), (True, "keychain", True, None))
        self.assertEqual((rows["ollama"]["needsKey"], rows["ollama"]["hasKey"], rows["ollama"]["configured"], rows["ollama"]["reachable"], rows["ollama"]["local"]), (False, False, True, True, True))
        status, body = self.call("GET", "/api/ai/providers?check=1")
        self.assertTrue(all(p["reachable"] for p in body["providers"]), [p["id"] for p in body["providers"] if not p["reachable"]])

    def test_keys_go_in_and_never_come_out(self):
        self.assertEqual(self.call("DELETE", "/api/ai/providers/anthropic/key")[1], {"id": "anthropic", "hasKey": False, "keySource": None})
        self.assertEqual(self.call("POST", "/api/ai/providers/anthropic/key", {"key": "has spaces in it"})[0], 400)
        self.assertEqual(self.call("POST", "/api/ai/providers/nope/key", {"key": SENTINEL})[0], 400)
        self.assertEqual(self.call("POST", "/api/ai/providers/anthropic/key", {"key": f"  {SENTINEL}\n"})[1], {"id": "anthropic", "hasKey": True, "keySource": "keychain"})
        self.assertEqual(keys.STORE.get("anthropic"), SENTINEL)

    def test_models_live_with_suggestions_and_defaults_when_the_provider_is_down(self):
        status, body = self.call("GET", "/api/ai/models?provider=anthropic")
        self.assertEqual((status, body["source"], body["default"]), (200, "live", "claude-opus-5-5"))
        self.assertEqual(body["models"][0], {"id": "claude-opus-5-5", "name": "Claude Opus 5.5", "context": 1000000, "suggested": True})   # both pages were read
        self.assertIn("claude-haiku-5-5", [m["id"] for m in body["models"]])
        self.assertTrue(next(m for m in body["models"] if m["id"] == "claude-sonnet-5-5")["unlisted"])       # suggested, though the list didn't have it
        self.assertEqual([m["id"] for m in self.call("GET", "/api/ai/models?provider=openai")[1]["models"]][:2], ["gpt-6.2-sol", "gpt-6-luna"])
        self.assertEqual(self.call("GET", "/api/ai/models?provider=ollama")[1]["models"], [{"id": "qwen2.5:1.5b", "name": "qwen2.5:1.5b", "context": 32768, "suggested": True}])
        self.assertEqual([s[1] for s in self.fake.seen if s[0] == "GET"][-1], "/api/tags")
        self.fake.scenario = "models_down"
        status, body = self.call("GET", "/api/ai/models?provider=anthropic")
        self.assertEqual((status, body["source"], body["error"]["code"]), (200, "defaults", "overloaded"))
        self.assertEqual([m["id"] for m in body["models"]], ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"])
        keys.STORE.delete("openai")
        self.assertEqual(self.call("GET", "/api/ai/models?provider=openai")[1]["error"]["code"], "no_key")

    def test_the_test_call(self):
        status, body = self.call("POST", "/api/ai/providers/anthropic/test", {})
        self.assertEqual((status, body["ok"], body["reply"], body["model"]), (200, True, "Hello there", "claude-opus-5-5"))
        self.assertEqual(self.sent()[3]["messages"], [{"role": "user", "content": "Reply with the single word: ready"}])
        self.fake.scenario = "auth"
        status, body = self.call("POST", "/api/ai/providers/openai/test", {"model": "gpt-6-luna"})
        self.assertEqual((status, body["ok"], body["error"]["code"]), (200, False, "auth"))

    def read_stream(self, stream_id):
        text, start = "", 0
        for _ in range(100):
            status, body = self.call("GET", f"/api/stream/{stream_id}?from={start}")
            text += "".join(body["chunks"])
            start = body["next"]
            if body["done"]:
                return text
        self.fail("the stream never ended")

    @staticmethod
    def parse_sse(text):
        return [json.loads(line[6:]) for line in text.split("\n") if line.startswith("data: ")]

    def test_chat_as_a_stream_the_page_reads(self):
        self.fake.scenario = "tools"
        status, body = self.call("POST", "/api/ai/chat", {"provider": "anthropic", "tools": TOOLS, "messages": [{"role": "user", "content": "weather?"}]})
        self.assertEqual((status, body["id"]), (200, body["stream"]))
        text = self.read_stream(body["stream"])
        self.assertIn("event: tool_call_delta\ndata: ", text)
        events = self.parse_sse(text)
        self.assertEqual((events[0]["type"], events[-1]["type"], events[-1]["reason"]), ("start", "stop", "tool_calls"))
        self.assertEqual(events[-1]["message"]["toolCalls"][0]["arguments"], {"location": "San Francisco, CA"})
        for _ in range(50):
            if not chat.CHATS:
                break
            time.sleep(0.05)
        self.assertEqual(chat.CHATS, {})                                                         # finished chats are forgotten

    def test_chat_as_server_sent_events_and_as_one_answer(self):
        status, raw = self.call("POST", "/api/ai/chat", {"provider": "openai", "messages": [{"role": "user", "content": "hi"}]}, headers={"Accept": "text/event-stream"}, raw=True)
        events = self.parse_sse(raw.decode())
        self.assertEqual(status, 200)
        self.assertEqual("".join(e["text"] for e in events if e["type"] == "text"), "Hello there")
        self.assertEqual(events[-1]["reason"], "end")
        status, body = self.call("POST", "/api/ai/chat", {"provider": "openai-chat", "stream": False, "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual((status, body["stop"], body["message"]["content"], body["provider"], body["usage"]["input"]), (200, "end", "Hello there", "openai-chat", 82))
        self.fake.scenario = "toolong"
        status, body = self.call("POST", "/api/ai/chat", {"provider": "anthropic", "stream": False, "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual((status, body["error"]["code"]), (200, "context_too_long"))
        self.assertEqual(self.call("POST", "/api/ai/chat", [1])[0], 400)

    def test_cancel_route(self):
        self.fake.scenario = "slow"
        status, body = self.call("POST", "/api/ai/chat", {"provider": "anthropic", "messages": [{"role": "user", "content": "hi"}]})
        self.assertTrue(self.fake.streaming.wait(10))
        self.assertEqual(self.call("POST", f"/api/ai/chat/{body['id']}/cancel", {})[1], {"cancelled": True})
        events = self.parse_sse(self.read_stream(body["stream"]))
        self.assertEqual((events[-1]["type"], events[-1]["reason"]), ("stop", "cancelled"))
        self.assertTrue(self.fake.dropped.wait(5))
        self.assertEqual(self.call("POST", "/api/ai/chat/0000000000000000/cancel", {})[1], {"cancelled": False})

    def test_the_key_never_appears_in_anything_apiman_says_or_stores(self):
        """A sentinel key, run through every route and every failure."""
        self.call("POST", "/api/ai/providers/anthropic/key", {"key": SENTINEL})
        self.call("GET", "/api/ai/settings")
        self.call("PUT", "/api/ai/settings", {"maskSecrets": True})
        self.call("GET", "/api/ai/providers?check=1")
        for scenario in ("text", "tools", "auth", "quota", "ratelimit", "toolong", "overloaded", "notfound", "redirect", "html", "miderror", "models_down"):
            self.fake.scenario = scenario
            for provider in ("anthropic", "openai", "openai-chat", "azure", "gemini"):
                self.call("GET", f"/api/ai/models?provider={provider}")
                self.call("POST", f"/api/ai/providers/{provider}/test", {})
                self.call("POST", "/api/ai/chat", {"provider": provider, "stream": False, "messages": [{"role": "user", "content": f"my key is {SENTINEL}?"}]})
                self.call("POST", "/api/ai/chat", {"provider": provider, "messages": [{"role": "user", "content": "hi"}]}, headers={"Accept": "text/event-stream"}, raw=True)
                status, body = self.call("POST", "/api/ai/chat", {"provider": provider, "tools": TOOLS, "messages": [{"role": "user", "content": "hi"}]})
                self.read_stream(body["stream"])
        self.call("POST", "/api/ai/providers/anthropic/key", {"key": "bad key " + SENTINEL})
        self.call("DELETE", "/api/ai/providers/anthropic/key")
        self.assertGreater(len(self.said), 300)
        for data in self.said:
            self.assertNotIn(SENTINEL.encode(), data)
        self.assertGreater(len([s for s in self.fake.seen if SENTINEL in json.dumps(s[2])]), 50)   # it did reach the provider, in headers only
        self.assertNotIn(SENTINEL, settings.SETTINGS_FILE.read_text())
        for folder in (self.data, settings.SETTINGS_FILE.parent):
            for f in folder.rglob("*"):
                if f.is_file():
                    self.assertNotIn(SENTINEL.encode(), f.read_bytes(), f)


class KeyStoreTest(unittest.TestCase):
    def test_the_systems_own_store_keeps_reads_and_forgets_a_key(self):
        """The real store of this system, with a throwaway entry. Skipped where there is none (a Linux box without a keyring)."""
        keep, keys.STORE = keys.STORE, None
        account = "apiman-selftest-" + uuid.uuid4().hex[:8]
        try:
            try:
                store = keys.store()
                store.set(account, SENTINEL)
            except keys.Unavailable as e:
                self.skipTest(f"no usable credential store here: {e}")
            self.assertEqual(store.get(account), SENTINEL)
            store.set(account, SENTINEL + "2")                                                   # replacing works
            self.assertEqual(store.get(account), SENTINEL + "2")
            self.assertIsNone(store.get(account + "-other"))
            store.delete(account)
            self.assertIsNone(store.get(account))
        finally:
            try:
                if keys.STORE is not None:
                    keys.STORE.delete(account)
            except Exception:
                pass
            keys.STORE = keep

    def test_error_text_is_scrubbed(self):
        self.assertEqual(outbound.clean(f"bad key {SENTINEL} given", SENTINEL), "bad key ••• given")
        self.assertNotIn("abcdef123456", outbound.clean("Authorization: Bearer abcdef123456 was rejected"))
        self.assertNotIn("sk-proj-abcdefgh12345678", outbound.clean("Incorrect API key provided: sk-proj-abcdefgh12345678."))
        self.assertEqual(outbound.clean("the model is overloaded"), "the model is overloaded")
        self.assertEqual(outbound.retry_after({"Retry-After": "7"}), 7.0)
        self.assertEqual(outbound.retry_after({"retry-after-ms": "1500", "Retry-After": "9"}), 1.5)
        self.assertIsNone(outbound.retry_after({"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}))
        self.assertIsInstance(base.TOO_LONG.search("This model's maximum context length is 8192 tokens"), object)


if __name__ == "__main__":
    unittest.main(verbosity=1)
