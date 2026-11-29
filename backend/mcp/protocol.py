"""MCP itself: JSON-RPC 2.0 messages in, replies out, whatever carries them (stdio.py, http.py).

Two eras of the protocol are served side by side (docs/mcp.md → Protocol):

  modern   2026-07-28: stateless. Every request names its protocol version and the client's capabilities in
           params._meta; there is no initialize, no session and no ping. server/discover says what this server is.
  legacy   2025-11-25, 2025-06-18, 2025-03-26, 2024-11-05: an initialize handshake first, then plain requests.

A request is modern when its _meta carries a modern protocol version, and legacy otherwise; nothing is remembered
between requests either way (the HTTP transport keeps the session ids legacy clients expect).

Every tool result, resource and prompt passes through context.Masker here before it is returned.
"""
import base64
import json
import threading
import urllib.parse

from . import approvals, product
from .context import Cancelled, Context, Masker, forget_saved
from .registry import check_arguments, load

MODERN = ("2026-07-28",)
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SUPPORTED = MODERN + LEGACY
META = "io.modelcontextprotocol/"
PROTOCOL_VERSION, CLIENT_CAPABILITIES, SERVER_INFO, SUBSCRIPTION_ID = META + "protocolVersion", META + "clientCapabilities", META + "serverInfo", META + "subscriptionId"

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603
HEADER_MISMATCH, MISSING_CLIENT_CAPABILITY, UNSUPPORTED_VERSION = -32020, -32021, -32022
LEGACY_RESOURCE_NOT_FOUND = -32002  # 2025-11-25 and earlier; the modern code is INVALID_PARAMS
MODERN_ERRORS = (HEADER_MISMATCH, MISSING_CLIENT_CAPABILITY, UNSUPPORTED_VERSION)

LIST_TTL_MS = 300_000   # how long a client may reuse the lists of tools and prompts: they change only with the app
DATA_TTL_MS = 5_000     # ...and the list of resources, which follows the data folder


class RpcError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


def error(mid, code, message, data=None):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message, **({"data": data} if data is not None else {})}}


def valid_id(mid):
    return isinstance(mid, (str, int)) and not isinstance(mid, bool)


def era(msg):
    """"modern" or "legacy" for a request, by the protocol version in its _meta (server/discover is always modern)."""
    params = msg.get("params") if isinstance(msg, dict) else None
    meta = params.get("_meta") if isinstance(params, dict) else None
    requested = meta.get(PROTOCOL_VERSION) if isinstance(meta, dict) else None
    if msg.get("method") == "server/discover" or (requested is not None and requested not in LEGACY):
        return "modern"
    return "legacy"


def server_info():
    return {"name": product.SERVER_NAME, "title": product.PRODUCT, "version": product.version()}


class Server:
    def __init__(self, registry=None, page_size=50):
        self.registry = registry or load()
        self.page_size = page_size
        self._inflight = {}  # (scope, request id) -> the Event that cancels it
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- cancellation
    def cancel(self, scope, request_id):
        with self._lock:
            ev = self._inflight.get((scope, json.dumps(request_id)))
        if ev:
            ev.set()

    def cancel_all(self, scope=None):
        with self._lock:
            events = [ev for (s, _), ev in self._inflight.items() if s == scope]
        for ev in events:
            ev.set()

    def busy(self, scope=None):
        with self._lock:
            return any(s == scope for s, _ in self._inflight)

    # ---------------------------------------------------------------- one message
    def handle(self, app, msg, scope=None, cancelled=None, notify=None):
        """The reply to one message, or None when there is none to send (a notification, a cancelled request).
        scope tells one client's request ids from another's (an HTTP session); notify(message) sends a notification
        that belongs to this request (progress) on the same channel."""
        if not isinstance(msg, dict):
            return error(None, INVALID_REQUEST, "A message is one JSON-RPC object (batches aren't supported).")
        mid, method = msg.get("id"), msg.get("method")
        if not isinstance(method, str):
            if "result" in msg or "error" in msg:
                return None  # a response: this server asks its clients nothing
            return error(mid if valid_id(mid) else None, INVALID_REQUEST, "Not a JSON-RPC request: no method.")
        params = msg.get("params")
        if "id" not in msg:  # a notification: never answered, and an unknown one is ignored
            if method == "notifications/cancelled" and isinstance(params, dict):
                self.cancel(scope, params.get("requestId"))
            return None
        if not valid_id(mid):
            return error(None, INVALID_REQUEST, "A request's id is a string or an integer.")
        if msg.get("jsonrpc") != "2.0":
            return error(mid, INVALID_REQUEST, 'Not JSON-RPC 2.0: "jsonrpc" must be "2.0".')
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return error(mid, INVALID_PARAMS, "params must be an object.")
        ev = cancelled or threading.Event()
        key = (scope, json.dumps(mid))
        with self._lock:
            self._inflight[key] = ev
        try:
            reply = {"jsonrpc": "2.0", "id": mid, "result": self.dispatch(app, method, params, mid, ev, notify)}
        except RpcError as e:
            reply = error(mid, e.code, e.message, e.data)
        except Cancelled:
            reply = None
        except Exception as e:  # a bug or a broken data folder: an internal error, with nothing secret in its text
            reply = error(mid, INTERNAL_ERROR, Masker(app).hide(f"Internal error: {e}"))
        finally:
            with self._lock:
                self._inflight.pop(key, None)
        return None if ev.is_set() else reply

    def dispatch(self, app, method, params, mid, ev, notify):
        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        requested = meta.get(PROTOCOL_VERSION)
        modern = False
        if requested is not None or method == "server/discover":
            if requested is None:
                raise RpcError(INVALID_PARAMS, f"Missing _meta[{PROTOCOL_VERSION!r}]: every request names its protocol version.")
            if requested in MODERN:
                modern = True
            elif requested not in LEGACY or method == "server/discover":
                raise RpcError(UNSUPPORTED_VERSION, "Unsupported protocol version", {"supported": list(SUPPORTED), "requested": requested})
        if modern and not isinstance(meta.get(CLIENT_CAPABILITIES), dict):
            raise RpcError(INVALID_PARAMS, f"Missing _meta[{CLIENT_CAPABILITIES!r}]: every request states the client's capabilities.")
        call = (self.MODERN_METHODS if modern else self.LEGACY_METHODS).get(method) or self.METHODS.get(method)
        if not call:
            hint = f" This server speaks MCP {MODERN[0]} without it." if modern and method in self.LEGACY_METHODS else ""
            raise RpcError(METHOD_NOT_FOUND, f"Method not found: {method}.{hint}")
        progress = None
        token = meta.get("progressToken")
        if notify and valid_id(token):
            last = [None]

            def progress(done, total=None, message=None):
                if last[0] is None or done > last[0]:  # progress only ever goes up
                    last[0] = done
                    notify({"jsonrpc": "2.0", "method": "notifications/progress",
                            "params": {"progressToken": token, "progress": done, **({"total": total} if total is not None else {}),
                                       **({"message": message} if message else {})}})
        ctx = Context(app, ev, progress)
        result = call(self, ctx, params, modern, mid, notify)
        if modern:
            result = {"resultType": "complete", **result, "_meta": {SERVER_INFO: server_info()}}
        return result

    # ---------------------------------------------------------------- lifecycle
    def capabilities(self):
        return {"tools": {}, "resources": {}, "prompts": {}}

    def instructions(self, ctx):
        return (f"{product.PRODUCT}'s data folder: {ctx.app.root}. Collections, environments and Robot projects come from there. "
                "Secret values are never returned: they show as •••.")

    def m_initialize(self, ctx, params, modern, mid, notify):
        asked = params.get("protocolVersion")
        return {"protocolVersion": asked if asked in LEGACY else LEGACY[0], "capabilities": self.capabilities(),
                "serverInfo": server_info(), "instructions": self.instructions(ctx)}

    def m_ping(self, ctx, params, modern, mid, notify):
        return {}

    def m_discover(self, ctx, params, modern, mid, notify):
        return {"supportedVersions": list(SUPPORTED), "capabilities": self.capabilities(), "instructions": self.instructions(ctx),
                "ttlMs": LIST_TTL_MS, "cacheScope": "private"}  # private: the instructions name this user's folder

    def m_listen(self, ctx, params, modern, mid, notify):
        """subscriptions/listen: this server's lists don't announce changes (clients go by ttlMs), so the stream is
        acknowledged with nothing subscribed and stays open until the client ends it."""
        if notify:
            notify({"jsonrpc": "2.0", "method": "notifications/subscriptions/acknowledged", "params": {"_meta": {SUBSCRIPTION_ID: mid}, "notifications": {}}})
        ctx.cancelled.wait()
        raise Cancelled()

    # ---------------------------------------------------------------- lists
    def page(self, items, cursor):
        start = 0
        if cursor is not None:
            try:
                start = json.loads(base64.urlsafe_b64decode(str(cursor).encode()))["o"]
                if not isinstance(start, int) or isinstance(start, bool) or not 0 < start <= len(items):
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                raise RpcError(INVALID_PARAMS, "Invalid cursor: list again from the start.") from None
        end = start + self.page_size
        nxt = base64.urlsafe_b64encode(json.dumps({"o": end}).encode()).decode() if end < len(items) else None
        return items[start:end], ({"nextCursor": nxt} if nxt else {})

    @staticmethod
    def cache(modern, ttl, scope):
        return {"ttlMs": ttl, "cacheScope": scope} if modern else {}

    def m_tools_list(self, ctx, params, modern, mid, notify):
        tools, more = self.page([t.listing() for t in self.registry.tools.values()], params.get("cursor"))
        return {"tools": tools, **more, **self.cache(modern, LIST_TTL_MS, "public")}

    def m_tools_call(self, ctx, params, modern, mid, notify):
        name = params.get("name")
        tool = self.registry.tools.get(name) if isinstance(name, str) else None
        if not tool:
            raise RpcError(INVALID_PARAMS, f"Unknown tool: {name}")
        args = params.get("arguments")
        args = {} if args is None else args
        if not isinstance(args, dict):
            raise RpcError(INVALID_PARAMS, "arguments must be an object.")
        try:
            problem = check_arguments(tool.input, args)
            if problem:
                raise ValueError(f"{tool.name}: {problem}.")
            if tool.destructive and not tool.read_only and approvals.ask_first():
                approvals.confirm(ctx, tool, args)  # returns once the user allowed it in ApiMan's window
            try:
                out = tool.handler(ctx, args)
            finally:
                if not tool.read_only:
                    forget_saved(ctx.app)
        except Cancelled:
            raise
        except Exception as e:  # a tool's failure is the assistant's to read and correct, not a protocol error
            return {"content": [{"type": "text", "text": Masker(ctx.app, ctx.secrets).hide(f"Error: {e}")}], "isError": True}
        out = Masker(ctx.app, ctx.secrets).value(out)  # every result, whatever the tool: nothing secret leaves
        shown = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, indent=1)
        structured = isinstance(out, dict) or (modern and isinstance(out, list))  # before 2026-07-28 only an object may be structured
        return {"content": [{"type": "text", "text": shown}], **({"structuredContent": out} if structured else {}), "isError": False}

    def _resources(self, ctx):
        rows = []
        for r in self.registry.resources:
            if not r.template:
                rows.append({"uri": r.uri, "name": r.name, **({"title": r.title} if r.title else {}), "description": r.description, "mimeType": r.mime})
            elif r.list:
                prefix = r.uri[:r.uri.index("{")]
                try:
                    found = r.list(ctx)
                except Exception:
                    found = []
                for arg, name, description in found:
                    rows.append({"uri": prefix + urllib.parse.quote(str(arg), safe=""), "name": name, "description": description, "mimeType": r.mime})
        return rows

    def m_resources_list(self, ctx, params, modern, mid, notify):
        rows, more = self.page(Masker(ctx.app).value(self._resources(ctx)), params.get("cursor"))
        return {"resources": rows, **more, **self.cache(modern, DATA_TTL_MS, "private")}

    def m_templates_list(self, ctx, params, modern, mid, notify):
        rows, more = self.page([{"uriTemplate": r.uri, "name": r.name, **({"title": r.title} if r.title else {}), "description": r.description, "mimeType": r.mime}
                                for r in self.registry.resources if r.template], params.get("cursor"))
        return {"resourceTemplates": rows, **more, **self.cache(modern, LIST_TTL_MS, "public")}

    def m_resources_read(self, ctx, params, modern, mid, notify):
        uri = params.get("uri")
        missing = RpcError(INVALID_PARAMS if modern else LEGACY_RESOURCE_NOT_FOUND, "Resource not found", {"uri": uri})
        if not isinstance(uri, str):
            raise RpcError(INVALID_PARAMS, "uri must be a string.")
        for r in self.registry.resources:
            arg = None
            if r.template:
                prefix = r.uri[:r.uri.index("{")]
                if not uri.startswith(prefix) or not uri[len(prefix):]:
                    continue
                arg = urllib.parse.unquote(uri[len(prefix):])
            elif uri != r.uri:
                continue
            try:
                out = r.read(ctx, uri, arg)
            except Cancelled:
                raise
            except (ValueError, LookupError, OSError):  # no such collection, project or run
                raise missing from None
            out = Masker(ctx.app, ctx.secrets).value(out)
            body = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, indent=1)
            return {"contents": [{"uri": uri, "mimeType": r.mime, "text": body}], **self.cache(modern, 0, "private")}
        raise missing

    def m_prompts_list(self, ctx, params, modern, mid, notify):
        rows, more = self.page([{"name": p.name, **({"title": p.title} if p.title else {}), "description": p.description, "arguments": p.arguments}
                                for p in self.registry.prompts.values()], params.get("cursor"))
        return {"prompts": rows, **more, **self.cache(modern, LIST_TTL_MS, "public")}

    def m_prompts_get(self, ctx, params, modern, mid, notify):
        name = params.get("name")
        p = self.registry.prompts.get(name) if isinstance(name, str) else None
        if not p:
            raise RpcError(INVALID_PARAMS, f"Unknown prompt: {name}")
        args = params.get("arguments")
        args = {} if args is None else args
        if not isinstance(args, dict) or any(not isinstance(v, str) for v in args.values()):
            raise RpcError(INVALID_PARAMS, "arguments must be an object of strings.")
        for a in p.arguments:
            if a.get("required") and not str(args.get(a["name"]) or "").strip():
                raise RpcError(INVALID_PARAMS, f"Missing argument: {a['name']}")
        try:
            built = p.build(ctx, args)
        except Cancelled:
            raise
        except (ValueError, LookupError, OSError) as e:
            raise RpcError(INVALID_PARAMS, Masker(ctx.app, ctx.secrets).hide(str(e))) from None
        messages = built if isinstance(built, list) else [{"role": "user", "content": {"type": "text", "text": str(built)}}]
        return {"description": p.description, "messages": Masker(ctx.app, ctx.secrets).value(messages)}

    METHODS = {"tools/list": m_tools_list, "tools/call": m_tools_call, "resources/list": m_resources_list, "resources/templates/list": m_templates_list,
               "resources/read": m_resources_read, "prompts/list": m_prompts_list, "prompts/get": m_prompts_get}
    MODERN_METHODS = {"server/discover": m_discover, "subscriptions/listen": m_listen}
    LEGACY_METHODS = {"initialize": m_initialize, "ping": m_ping}
