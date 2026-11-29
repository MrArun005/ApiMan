"""Self-check for ApiMan's MCP server (backend/mcp/): the protocol over both transports, HTTP auth, masking, and the
AI-app installers against fake home folders. Run by `python3 test_server.py` (or alone: python3 test_mcp.py)."""
import base64
import http.client
import io
import json
import os
import queue
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from backend import config, http_handler, stores
from backend.mcp import clients, configfiles, product, protocol, registry, stdio
from backend.mcp import http as mcp_http
from backend.mcp.context import ApiMan

SECRET = "s3cret-token-value-9"
META = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {},
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"}}
SLOW_STARTED, SLOW_CANCELLED = threading.Event(), threading.Event()


class EchoAuth(BaseHTTPRequestHandler):
    def do_GET(self):
        data = json.dumps({"path": self.path, "auth": self.headers.get("Authorization"), "note": f"the server saw {self.headers.get('Authorization')}"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def make_data(folder, echo_port):
    os.makedirs(os.path.join(folder, "environments"), exist_ok=True)
    with open(os.path.join(folder, "demo.json"), "w") as f:
        json.dump({"info": {"name": "Demo", "schema": stores.SCHEMA_V21},
                   "auth": {"type": "bearer", "bearer": [{"key": "token", "value": "{{token}}"}]},
                   "item": [{"name": "Users", "item": [{"name": "Get user", "request": {"method": "GET", "url": "{{base}}/users/7",
                                                                                         "header": [{"key": "X-Api-Key", "value": "{{token}}"}]}}]}]}, f)
    with open(os.path.join(folder, "environments", "Dev.json"), "w") as f:
        json.dump({"name": "Dev", "values": [{"key": "base", "value": f"http://127.0.0.1:{echo_port}"}, {"key": "token", "value": SECRET, "type": "secret"}]}, f)


def make_registry():
    """ApiMan's own tools, resources and prompts, plus three test tools: one that leaks a secret, one that is slow."""
    real, reg = registry.load(), registry.Registry()
    reg.tools, reg.resources, reg.prompts = dict(real.tools), list(real.resources), dict(real.prompts)

    @reg.tool("leak", "Returns an environment's values as they are saved (a careless tool).", read_only=True)
    def leak(ctx, a):
        values, _ = ctx.app.env_values("Dev")
        return {"values": values, "password": "hunter2-hunter2", "text": f"token is {values['token']}", "list": [values["token"]], "count": 3}

    @reg.tool("slow", "Waits until it is cancelled.", input=registry.obj(seconds=registry.number("how long")))
    def slow(ctx, a):
        SLOW_STARTED.set()
        ctx.progress(1, 3, "started")
        if ctx.cancelled.wait(float(a.get("seconds") or 20)):
            SLOW_CANCELLED.set()
            ctx.check()
        return {"done": True}

    @reg.tool("words", "A list.", read_only=True)
    def words(ctx, a):
        return ["a", "b"]
    return reg


class Rpc:
    """A client over one transport. call() sends one request and returns its reply (or None when none comes)."""
    ids = 0

    def request(self, method, params=None, modern=True, version=None):
        Rpc.ids += 1
        params = dict(params or {})
        if modern:
            params["_meta"] = {**META, **({"io.modelcontextprotocol/protocolVersion": version} if version else {}), **params.get("_meta", {})}
        return {"jsonrpc": "2.0", "id": Rpc.ids, "method": method, "params": params}

    def call(self, method, params=None, modern=True, version=None, **kw):
        return self.send(self.request(method, params, modern, version), **kw)

    def result(self, method, params=None, modern=True):
        reply = self.call(method, params, modern)
        assert "result" in reply, reply
        return reply["result"]

    def tool(self, name, modern=True, **args):
        r = self.result("tools/call", {"name": name, "arguments": args}, modern)
        return r.get("isError", False), r["content"][0]["text"], r


class StdioRpc(Rpc):
    """stdio.serve() on a pair of pipes, in this process (so the tests choose its registry and page size)."""

    def __init__(self, app, server):
        to_r, to_w = os.pipe()
        from_r, from_w = os.pipe()
        self.inp = os.fdopen(to_w, "w", encoding="utf-8")
        self.out = os.fdopen(from_r, "r", encoding="utf-8")
        srv_in, srv_out = os.fdopen(to_r, "r", encoding="utf-8"), os.fdopen(from_w, "w", encoding="utf-8")
        self.lines = queue.Queue()
        self.thread = threading.Thread(target=lambda: (stdio.serve(app, srv_in, srv_out, server), srv_out.close(), srv_in.close()), daemon=True)
        self.thread.start()
        threading.Thread(target=self._read, daemon=True).start()
        self.notifications = []

    def _read(self):
        for line in self.out:
            self.lines.put(json.loads(line))
        self.lines.put(None)

    def write(self, msg):
        self.inp.write((msg if isinstance(msg, str) else json.dumps(msg)) + "\n")
        self.inp.flush()

    def read(self, timeout=10):
        try:
            return self.lines.get(timeout=timeout)
        except queue.Empty:
            return None

    def send(self, msg, timeout=10):
        self.write(msg)
        while True:
            reply = self.read(timeout)
            if reply is None or "id" in reply and "method" not in reply:
                return reply
            self.notifications.append(reply)

    def close(self):
        self.inp.close()
        self.thread.join(15)


class HttpRpc(Rpc):
    def __init__(self, port, token):
        self.port, self.token, self.session, self.status, self.headers = port, token, None, None, {}
        self.notifications = []

    def post(self, msg, headers=None, token=True, accept="application/json, text/event-stream", raw=None):
        h = {"Content-Type": "application/json", **({"Accept": accept} if accept else {}), **({"Authorization": f"Bearer {self.token}"} if token else {})}
        if isinstance(msg, dict) and isinstance(msg.get("params"), dict) and "io.modelcontextprotocol/protocolVersion" in msg["params"].get("_meta", {}):
            h["MCP-Protocol-Version"] = msg["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"]
            h["Mcp-Method"] = msg["method"]
            name = msg["params"].get("uri" if msg["method"] == "resources/read" else "name")
            if msg["method"] in ("tools/call", "prompts/get", "resources/read") and name is not None:
                h["Mcp-Name"] = name if name.isascii() else "=?base64?" + base64.b64encode(name.encode()).decode() + "?="
        elif self.session:
            h["Mcp-Session-Id"] = self.session
        h.update(headers or {})
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        conn.request("POST", "/mcp", body=raw if raw is not None else json.dumps(msg).encode(), headers={k: v for k, v in h.items() if v is not None})
        return conn, conn.getresponse()

    def send(self, msg, timeout=10, **kw):
        conn, res = self.post(msg, **kw)
        try:
            self.status, self.headers = res.status, dict(res.getheaders())
            body = res.read().decode()
        finally:
            conn.close()
        if res.getheader("Mcp-Session-Id"):
            self.session = res.getheader("Mcp-Session-Id")
        if (res.getheader("Content-Type") or "").startswith("text/event-stream"):
            events = [json.loads(line[6:]) for line in body.split("\n") if line.startswith("data: ")]
            self.notifications += [e for e in events if "method" in e]
            return next((e for e in events if "id" in e and "method" not in e), None)
        return json.loads(body) if body else None

    def close(self):
        pass


class Conformance:
    """The protocol as a client sees it; run over stdio and over HTTP."""

    # ---- lifecycle and versions
    def test_discover_names_versions_capabilities_and_the_server(self):
        r = self.rpc.result("server/discover")
        self.assertEqual(r["resultType"], "complete")
        self.assertEqual(r["supportedVersions"][0], "2026-07-28")
        self.assertIn("2025-11-25", r["supportedVersions"])
        self.assertEqual(set(r["capabilities"]), {"tools", "resources", "prompts"})
        self.assertEqual(r["_meta"]["io.modelcontextprotocol/serverInfo"]["name"], product.SERVER_NAME)
        self.assertGreaterEqual(r["ttlMs"], 0)
        self.assertIn(r["cacheScope"], ("public", "private"))

    def test_an_unsupported_version_is_refused_with_the_supported_ones(self):
        e = self.rpc.call("tools/list", version="1900-01-01")["error"]
        self.assertEqual(e["code"], -32022)
        self.assertEqual(e["data"]["requested"], "1900-01-01")
        self.assertIn("2026-07-28", e["data"]["supported"])
        e = self.rpc.call("server/discover", version="2025-11-25")["error"]   # discover exists only in the stateless protocol
        self.assertEqual(e["code"], -32022)

    def test_a_modern_request_must_state_version_and_capabilities(self):
        msg = self.rpc.request("server/discover", modern=False)
        self.assertEqual(self.rpc.send(msg)["error"]["code"], -32602)
        msg = self.rpc.request("tools/list")
        del msg["params"]["_meta"]["io.modelcontextprotocol/clientCapabilities"]
        self.assertEqual(self.rpc.send(msg)["error"]["code"], -32602)

    def test_initialize_negotiates_the_version(self):
        r = self.rpc.result("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}}, modern=False)
        self.assertEqual(r["protocolVersion"], "2025-06-18")           # the client's, when it is supported
        self.assertEqual(r["serverInfo"]["name"], product.SERVER_NAME)
        self.assertNotIn("resultType", r)
        r = self.rpc.result("initialize", {"protocolVersion": "2099-01-01", "capabilities": {}}, modern=False)
        self.assertEqual(r["protocolVersion"], "2025-11-25")           # else the latest handshake revision this server speaks
        self.assertEqual(self.rpc.result("ping", modern=False), {})

    def test_ping_and_initialize_are_not_part_of_the_stateless_protocol(self):
        self.assertEqual(self.rpc.call("ping")["error"]["code"], -32601)
        self.assertEqual(self.rpc.call("initialize", {"protocolVersion": "2026-07-28"})["error"]["code"], -32601)
        self.assertEqual(self.rpc.call("nope")["error"]["code"], -32601)
        self.legacy()
        self.assertEqual(self.rpc.call("nope", modern=False)["error"]["code"], -32601)
        self.assertEqual(self.rpc.call("server/nope", modern=False)["error"]["code"], -32601)

    # ---- lists
    def test_tools_list_is_paged_and_the_same_every_time(self):
        for modern in (True, False):
            if not modern:
                self.legacy()
            names, cursor, pages = [], None, 0
            while True:
                r = self.rpc.result("tools/list", {"cursor": cursor} if cursor is not None else {}, modern)
                self.assertLessEqual(len(r["tools"]), 4)
                names += [t["name"] for t in r["tools"]]
                pages += 1
                if modern:
                    self.assertEqual((r["resultType"], r["cacheScope"]), ("complete", "public"))
                    self.assertGreater(r["ttlMs"], 0)
                cursor = r.get("nextCursor")
                if cursor is None:
                    break
            self.assertGreater(pages, 2)
            self.assertEqual(names, list(self.registry.tools))
        self.assertEqual(self.rpc.call("tools/list", {"cursor": "not-a-cursor"})["error"]["code"], -32602)
        tool = next(t for t in self.rpc.result("tools/list")["tools"] if t["name"] == "list_collections")
        self.assertEqual(tool["inputSchema"]["type"], "object")
        self.assertEqual(tool["annotations"], {"title": "List collections", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})

    def test_every_tool_declares_a_schema_and_annotations(self):
        for t in self.registry.tools.values():
            row = t.listing()
            self.assertEqual(row["inputSchema"].get("type"), "object", t.name)
            self.assertEqual(set(row["annotations"]) - {"title"}, {"readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"}, t.name)
            self.assertTrue(row["description"], t.name)

    # ---- calls
    def test_call_returns_text_and_structured_content(self):
        err, text, r = self.rpc.tool("send_request", collection="Demo", request="Get user", environment="Dev")
        self.assertFalse(err, text)
        self.assertEqual(r["structuredContent"], json.loads(text))
        self.assertEqual(r["structuredContent"]["status"], 200)
        self.assertEqual(r["resultType"], "complete")
        err, text, r = self.rpc.tool("words")
        self.assertEqual(r["structuredContent"], ["a", "b"])               # 2026-07-28: any JSON value
        self.legacy()
        err, text, r = self.rpc.tool("words", modern=False)
        self.assertNotIn("structuredContent", r)                           # before it: only an object
        self.assertEqual(json.loads(text), ["a", "b"])
        err, text, r = self.rpc.tool("list_environments", modern=False)
        self.assertNotIn("resultType", r)

    def test_call_errors(self):
        e = self.rpc.call("tools/call", {"name": "nope", "arguments": {}})["error"]
        self.assertEqual(e["code"], -32602)                                # an unknown tool is a protocol error
        self.assertEqual(self.rpc.call("tools/call", {"name": "list_requests", "arguments": []})["error"]["code"], -32602)
        err, text, _ = self.rpc.tool("list_requests")                      # a bad call is the assistant's to correct
        self.assertTrue(err)
        self.assertIn("missing argument 'collection'", text)
        err, text, _ = self.rpc.tool("list_requests", collection="Demo", extra=1)
        self.assertTrue(err)
        self.assertIn("unknown argument 'extra'", text)
        err, text, _ = self.rpc.tool("list_requests", collection=7)
        self.assertTrue(err)
        self.assertIn("must be a string", text)

    def test_extra_variables_stay_as_strict_as_they_were(self):
        for variables, why in (({"base": "http://evil.example"}, "would change where this request goes"), ({"token": "other-token-9"}, "used by this request's auth"),
                               ({"x": "{{token}}"}, "plain values"), ({"a": "{", "b": "{token}}"}, "plain values")):
            err, text, _ = self.rpc.tool("send_request", collection="Demo", request="Get user", environment="Dev", variables=variables)
            self.assertTrue(err, text)
            self.assertIn(why, text)
            self.assertNotIn(SECRET, text)

    # ---- masking
    def test_no_tool_result_carries_a_secret(self):
        err, text, r = self.rpc.tool("send_request", collection="Demo", request="Get user", environment="Dev")
        self.assertNotIn(SECRET, json.dumps(r))                            # the echo server sent it back three ways
        self.assertIn("•••", text)
        err, text, r = self.rpc.tool("leak")                               # a tool that hands back what it read
        self.assertFalse(err)
        self.assertNotIn(SECRET, json.dumps(r, ensure_ascii=False))
        self.assertNotIn("hunter2", json.dumps(r))                         # a field named password, whatever it holds
        self.assertEqual(r["structuredContent"]["values"]["token"], "•••")
        self.assertEqual(r["structuredContent"]["text"], "token is •••")
        self.assertEqual(r["structuredContent"]["list"], ["•••"])
        self.assertEqual(r["structuredContent"]["count"], 3)
        self.assertTrue(r["structuredContent"]["values"]["base"].startswith("http://127.0.0.1"))

    # ---- resources and prompts
    def test_resources(self):
        r = self.rpc.result("resources/list")
        uris, cursor = [x["uri"] for x in r["resources"]], r.get("nextCursor")
        while cursor is not None:
            r = self.rpc.result("resources/list", {"cursor": cursor})
            uris += [x["uri"] for x in r["resources"]]
            cursor = r.get("nextCursor")
        self.assertEqual(r["cacheScope"], "private")
        for uri in ("apiman://collections", "apiman://environments", "apiman://robot/projects", "apiman://runs", "apiman://collections/demo.json"):
            self.assertIn(uri, uris)
        templates = [t["uriTemplate"] for t in self.rpc.result("resources/templates/list")["resourceTemplates"]]
        self.assertEqual(templates, ["apiman://collections/{id}", "apiman://runs/{id}"])
        r = self.rpc.result("resources/read", {"uri": "apiman://collections/demo.json"})
        col = json.loads(r["contents"][0]["text"])
        self.assertEqual((r["contents"][0]["uri"], r["contents"][0]["mimeType"]), ("apiman://collections/demo.json", "application/json"))
        self.assertEqual((col["requests"][0]["name"], col["requests"][0]["auth"], col["requests"][0]["headers"]["X-Api-Key"]), ("Get user", "bearer", "•••"))
        self.assertEqual((r["ttlMs"], r["cacheScope"]), (0, "private"))
        envs = json.loads(self.rpc.result("resources/read", {"uri": "apiman://environments"})["contents"][0]["text"])
        self.assertEqual(envs["environments"][0]["variables"], ["base", "token"])       # names only
        for uri in ("apiman://collections", "apiman://environments", "apiman://collections/demo.json", "apiman://runs", "apiman://robot/projects"):
            self.assertNotIn(SECRET, json.dumps(self.rpc.result("resources/read", {"uri": uri})))

    def test_a_missing_resource_is_an_error_not_an_empty_answer(self):
        e = self.rpc.call("resources/read", {"uri": "apiman://collections/nope.json"})["error"]
        self.assertEqual((e["code"], e["data"]["uri"]), (-32602, "apiman://collections/nope.json"))
        self.assertEqual(self.rpc.call("resources/read", {"uri": "file:///etc/passwd"})["error"]["code"], -32602)
        self.assertEqual(self.rpc.call("resources/read", {"uri": "apiman://runs/../../x"})["error"]["code"], -32602)
        self.legacy()
        self.assertEqual(self.rpc.call("resources/read", {"uri": "apiman://collections/nope.json"}, modern=False)["error"]["code"], -32002)

    def test_prompts(self):
        r = self.rpc.result("prompts/list")
        self.assertEqual([p["name"] for p in r["prompts"]], ["test_collection", "investigate_failing_run", "explain_request"])
        self.assertEqual(r["prompts"][0]["arguments"][0], {"name": "collection", "description": "Collection name or id", "required": True})
        r = self.rpc.result("prompts/get", {"name": "test_collection", "arguments": {"collection": "Demo", "environment": "Dev"}})
        msg = r["messages"][0]
        self.assertEqual((msg["role"], msg["content"]["type"]), ("user", "text"))
        self.assertIn("Users / Get user", msg["content"]["text"])
        r = self.rpc.result("prompts/get", {"name": "explain_request", "arguments": {"collection": "Demo", "request": "Get user"}})
        self.assertIn("GET {{base}}/users/7", r["messages"][0]["content"]["text"])
        self.assertEqual(self.rpc.call("prompts/get", {"name": "nope"})["error"]["code"], -32602)
        self.assertEqual(self.rpc.call("prompts/get", {"name": "test_collection", "arguments": {}})["error"]["code"], -32602)
        self.assertEqual(self.rpc.call("prompts/get", {"name": "test_collection", "arguments": {"collection": "Nope"}})["error"]["code"], -32602)
        self.assertEqual(self.rpc.call("prompts/get", {"name": "investigate_failing_run", "arguments": {}})["error"]["code"], -32602)  # no failed run yet

    def legacy(self):
        """Legacy requests need the handshake first (over HTTP: a session)."""
        self.rpc.result("initialize", {"protocolVersion": "2025-11-25", "capabilities": {}}, modern=False)


class McpBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.echo = ThreadingHTTPServer(("127.0.0.1", 0), EchoAuth)
        threading.Thread(target=cls.echo.serve_forever, daemon=True).start()
        cls.data = os.path.join(cls.tmp.name, "data")
        make_data(cls.data, cls.echo.server_address[1])
        cls.registry = make_registry()
        cls.server = protocol.Server(cls.registry, page_size=4)

    @classmethod
    def tearDownClass(cls):
        cls.echo.shutdown()
        cls.echo.server_close()
        cls.tmp.cleanup()

    def setUp(self):
        SLOW_STARTED.clear()
        SLOW_CANCELLED.clear()


class McpStdioTest(Conformance, McpBase):
    def setUp(self):
        super().setUp()
        self.rpc = StdioRpc(ApiMan(self.data), self.server)

    def tearDown(self):
        self.rpc.close()

    def test_errors_notifications_and_utf8(self):
        self.assertEqual(self.rpc.send("{not json")["error"], {"code": -32700, "message": "Parse error"})
        self.assertEqual(self.rpc.send([self.rpc.request("server/discover")])["error"]["code"], -32600)   # no batches
        self.assertEqual(self.rpc.send({"jsonrpc": "2.0", "id": None, "method": "server/discover"})["error"]["code"], -32600)
        self.assertEqual(self.rpc.send({"jsonrpc": "1.0", "id": 5, "method": "server/discover"})["error"]["code"], -32600)
        self.assertEqual(self.rpc.send({"jsonrpc": "2.0", "id": 6, "method": "tools/list", "params": [1]})["error"]["code"], -32602)
        self.rpc.write({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.rpc.write({"jsonrpc": "2.0", "method": "notifications/something/new", "params": {"x": 1}})    # unknown: ignored
        self.rpc.write({"jsonrpc": "2.0", "id": 99, "result": {}})                                          # a stray response: ignored
        self.assertEqual(self.rpc.result("server/discover")["resultType"], "complete")                      # nothing was answered in between
        self.assertEqual(self.rpc.notifications, [])
        err, text, _ = self.rpc.tool("leak")
        self.assertIn("•••", text)                                                                          # the dots survive the pipe

    def test_a_cancelled_request_stops_and_is_never_answered(self):
        msg = self.rpc.request("tools/call", {"name": "slow", "arguments": {}, "_meta": {"progressToken": "p1"}})
        self.rpc.write(msg)
        self.assertTrue(SLOW_STARTED.wait(5))
        self.rpc.write({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": msg["id"], "reason": "test"}})
        self.assertTrue(SLOW_CANCELLED.wait(5))
        reply = self.rpc.call("server/discover")                            # the next answer is this one's, not the cancelled call's
        self.assertIn("supportedVersions", reply["result"])
        self.assertEqual([n["method"] for n in self.rpc.notifications], ["notifications/progress"])
        self.assertEqual(self.rpc.notifications[0]["params"], {"progressToken": "p1", "progress": 1, "total": 3, "message": "started"})
        self.rpc.write({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 424242}})   # unknown id: ignored
        self.assertIsNone(self.rpc.read(0.3))

    def test_two_calls_run_at_once(self):
        slow = self.rpc.request("tools/call", {"name": "slow", "arguments": {"seconds": 1.5}})
        self.rpc.write(slow)
        self.assertTrue(SLOW_STARTED.wait(5))
        t = time.time()
        fast = self.rpc.call("tools/list")
        self.assertLess(time.time() - t, 1)
        self.assertIn("tools", fast["result"])
        self.assertEqual(self.rpc.read(10)["id"], slow["id"])

    def test_listen_is_acknowledged_and_ends_when_cancelled(self):
        msg = self.rpc.request("subscriptions/listen", {"notifications": {"toolsListChanged": True}})
        self.rpc.write(msg)
        ack = self.rpc.read(5)
        self.assertEqual(ack["method"], "notifications/subscriptions/acknowledged")
        self.assertEqual(ack["params"], {"_meta": {"io.modelcontextprotocol/subscriptionId": msg["id"]}, "notifications": {}})
        self.rpc.write({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": msg["id"]}})
        self.assertIn("result", self.rpc.call("server/discover"))

    def test_stdin_closing_ends_the_server_after_answering(self):
        self.rpc.write(self.rpc.request("tools/list"))
        self.rpc.inp.close()
        self.assertIn("tools", self.rpc.read(10)["result"])
        self.assertIsNone(self.rpc.read(10))
        self.rpc.thread.join(10)
        self.assertFalse(self.rpc.thread.is_alive())


class McpHttpTest(Conformance, McpBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.keep = (http_handler.Handler.stores, mcp_http.TOKEN_FILE, mcp_http._SERVER, mcp_http.SLOW_AFTER, mcp_http.KEEPALIVE, clients.DEFAULT_ENV, config.SERVER_PORT)
        http_handler.Handler.stores = stores.make_stores(cls.data)
        mcp_http.TOKEN_FILE = Path(cls.tmp.name) / "home" / ".apiman-mcp.json"
        mcp_http.TOKEN_FILE.parent.mkdir()
        mcp_http._SERVER, mcp_http.SLOW_AFTER, mcp_http.KEEPALIVE = cls.server, 0.3, 0.2
        clients.DEFAULT_ENV = clients.Env(home=mcp_http.TOKEN_FILE.parent, platform="linux", environ={}, which=lambda name: None)
        cls.app = ThreadingHTTPServer(("127.0.0.1", 0), http_handler.Handler)
        threading.Thread(target=cls.app.serve_forever, daemon=True).start()
        cls.port = cls.app.server_address[1]
        config.SERVER_PORT = cls.port

    @classmethod
    def tearDownClass(cls):
        cls.app.shutdown()
        cls.app.server_close()
        (http_handler.Handler.stores, mcp_http.TOKEN_FILE, mcp_http._SERVER, mcp_http.SLOW_AFTER, mcp_http.KEEPALIVE, clients.DEFAULT_ENV, config.SERVER_PORT) = cls.keep
        mcp_http.SESSIONS.clear()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        http_handler.Handler.stores = stores.make_stores(self.data)
        self.rpc = HttpRpc(self.port, mcp_http.token())

    def api(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        conn.request(method, path, body=json.dumps(body).encode() if body is not None else None,
                     headers={config.TOKEN_HEADER: http_handler.SESSION_TOKEN, "Content-Type": "application/json"})
        res = conn.getresponse()
        data = res.read()
        conn.close()
        return res.status, (json.loads(data) if (res.getheader("Content-Type") or "").startswith("application/json") else data), res

    # ---- who may call
    def test_a_missing_or_wrong_token_is_401(self):
        msg = self.rpc.request("server/discover")
        for kw in ({"token": False}, {"headers": {"Authorization": "Bearer wrong"}}, {"headers": {"Authorization": f"Basic {self.rpc.token}"}},
                   {"headers": {"Authorization": f"Bearer {http_handler.SESSION_TOKEN}"}}):       # the page's token is not the MCP token
            conn, res = self.rpc.post(msg, **kw)
            body = res.read()
            conn.close()
            self.assertEqual(res.status, 401, kw)
            self.assertTrue(res.getheader("WWW-Authenticate").startswith("Bearer"))
            self.assertNotIn(self.rpc.token.encode(), body)
        conn, res = self.rpc.post(msg, headers={config.TOKEN_HEADER: http_handler.SESSION_TOKEN}, token=False)
        res.read()
        conn.close()
        self.assertEqual(res.status, 401)

    def test_another_origin_or_host_is_403(self):
        msg = self.rpc.request("server/discover")
        for headers in ({"Origin": "http://evil.example"}, {"Origin": "null"}, {"Host": "evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
            conn, res = self.rpc.post(msg, headers=headers)
            res.read()
            conn.close()
            self.assertEqual(res.status, 403, headers)
        conn, res = self.rpc.post(msg, headers={"Origin": f"http://127.0.0.1:{self.port}"})      # the app's own page may
        res.read()
        conn.close()
        self.assertEqual(res.status, 200)

    def test_the_token_file_is_owner_only_and_can_be_rotated(self):
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(mcp_http.TOKEN_FILE.stat().st_mode), 0o600)
        status, info, _ = self.api("GET", "/api/mcp")
        self.assertEqual((status, info["http"]["token"], info["http"]["url"]), (200, self.rpc.token, f"http://127.0.0.1:{self.port}/mcp"))
        self.assertEqual(info["protocolVersions"][0], "2026-07-28")
        self.assertEqual(info["stdio"]["args"][0].endswith("mcp_server.py"), True)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)                      # the page's routes need the page's token
        conn.request("GET", "/api/mcp", headers={"Authorization": f"Bearer {self.rpc.token}"})
        self.assertEqual(conn.getresponse().status, 403)
        conn.close()
        self.legacy()
        old, session = self.rpc.token, self.rpc.session
        status, info, _ = self.api("POST", "/api/mcp/token/rotate", {})
        self.assertNotEqual(info["http"]["token"], old)
        self.assertEqual(json.loads(mcp_http.TOKEN_FILE.read_text())["token"], info["http"]["token"])
        self.rpc.call("server/discover")
        self.assertEqual(self.rpc.status, 401)                                                    # the old token is dead
        self.rpc.token = info["http"]["token"]
        self.assertIn("result", self.rpc.call("server/discover"))
        self.rpc.session = session
        self.rpc.call("tools/list", modern=False)
        self.assertEqual(self.rpc.status, 404)                                                    # and so are the sessions opened with it

    # ---- the stateless protocol's headers
    def test_headers_must_match_the_body(self):
        call = self.rpc.request("tools/call", {"name": "list_collections", "arguments": {}})
        for headers, part in (({"MCP-Protocol-Version": None}, "MCP-Protocol-Version header is missing"), ({"MCP-Protocol-Version": "2025-11-25"}, "does not match"),
                              ({"Mcp-Method": None}, "Mcp-Method header is missing"), ({"Mcp-Method": "tools/list"}, "does not match"),
                              ({"Mcp-Name": None}, "Mcp-Name header is missing"), ({"Mcp-Name": "send_http"}, "does not match")):
            reply = self.rpc.send(call, headers=headers)
            self.assertEqual((self.rpc.status, reply["error"]["code"]), (400, -32020), headers)
            self.assertIn(part, reply["error"]["message"])
        reply = self.rpc.send(call, headers={"Mcp-Name": "=?base64?" + base64.b64encode(b"list_collections").decode() + "?="})
        self.assertEqual((self.rpc.status, reply["result"]["isError"]), (200, False))            # an encoded name is decoded before comparing
        reply = self.rpc.send(call, headers={"mcp-method": "tools/call", "Mcp-Method": None})     # header names are case-insensitive
        self.assertEqual(self.rpc.status, 200)

    def test_status_codes_of_the_stateless_protocol(self):
        self.rpc.call("tools/list", version="1900-01-01")
        self.assertEqual(self.rpc.status, 400)                                                    # unsupported version
        self.rpc.call("ping")
        self.assertEqual(self.rpc.status, 404)                                                    # unknown method
        msg = self.rpc.request("tools/list")
        del msg["params"]["_meta"]["io.modelcontextprotocol/clientCapabilities"]
        self.rpc.send(msg)
        self.assertEqual(self.rpc.status, 400)                                                    # a required _meta field is missing
        self.rpc.call("tools/call", {"name": "nope"})
        self.assertEqual(self.rpc.status, 200)                                                    # the answer is in the JSON-RPC error
        self.assertNotIn("Mcp-Session-Id", self.rpc.headers)                                      # no session is minted

    def test_bodies_that_are_not_one_message(self):
        for raw, code, status in ((b"{not json", -32700, 400), (b"[]", -32600, 400), (b'"x"', -32600, 400)):
            reply = self.rpc.send(None, raw=raw)
            self.assertEqual((self.rpc.status, reply["error"]["code"]), (status, code))
        conn, res = self.rpc.post(None, raw=b"")
        res.read()
        conn.close()
        self.assertEqual(res.status, 400)
        for method, want in (("GET", 405), ("PUT", 405), ("DELETE", 405)):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            conn.request(method, "/mcp", headers={"Authorization": f"Bearer {self.rpc.token}"})
            res = conn.getresponse()
            res.read()
            conn.close()
            self.assertEqual(res.status, want, method)

    # ---- sessions of the handshake-based protocol
    def test_session_ids(self):
        self.rpc.call("tools/list", modern=False)
        self.assertEqual(self.rpc.status, 400)                                                    # no session yet
        self.legacy()
        sid = self.rpc.session
        self.assertGreaterEqual(len(sid), 24)
        self.assertIn("tools", self.rpc.call("tools/list", modern=False)["result"])
        reply = self.rpc.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual((self.rpc.status, reply), (202, None))                                   # a notification: accepted, no body
        self.rpc.send({"jsonrpc": "2.0", "method": "notifications/whatever"})
        self.assertEqual(self.rpc.status, 202)
        self.rpc.send(self.rpc.request("tools/list", modern=False), headers={"MCP-Protocol-Version": "2025-11-25"})
        self.assertEqual(self.rpc.status, 200)
        self.rpc.send(self.rpc.request("tools/list", modern=False), headers={"MCP-Protocol-Version": "1999-01-01"})
        self.assertEqual(self.rpc.status, 400)
        self.rpc.send(self.rpc.request("tools/list", modern=False), headers={"Mcp-Session-Id": "nope"})
        self.assertEqual(self.rpc.status, 404)                                                    # unknown: initialize again
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("DELETE", "/mcp", headers={"Authorization": f"Bearer {self.rpc.token}", "Mcp-Session-Id": sid})
        self.assertEqual(conn.getresponse().status, 200)
        conn.close()
        self.rpc.call("tools/list", modern=False)
        self.assertEqual(self.rpc.status, 404)                                                    # ended

    # ---- long calls
    def test_a_slow_call_streams_progress_and_does_not_block_the_page(self):
        box = {}
        msg = self.rpc.request("tools/call", {"name": "slow", "arguments": {"seconds": 2}, "_meta": {"progressToken": 7}})
        t = threading.Thread(target=lambda: box.update(reply=self.rpc.send(msg, timeout=20)))
        t.start()
        self.assertTrue(SLOW_STARTED.wait(5))
        started = time.time()
        status, info, _ = self.api("GET", "/api/info")                                            # while the tool is still running
        self.assertEqual(status, 200)
        self.assertLess(time.time() - started, 1)
        self.assertIn("tools", HttpRpc(self.port, self.rpc.token).call("tools/list")["result"])   # and so is another MCP call
        self.assertLess(time.time() - started, 1.5)
        t.join(20)
        self.assertEqual(box["reply"]["result"]["structuredContent"], {"done": True})
        self.assertTrue(self.rpc.headers["Content-Type"].startswith("text/event-stream"))
        self.assertEqual(self.rpc.notifications[0]["params"]["progressToken"], 7)

    def test_a_client_that_takes_only_json_gets_json_however_long(self):
        reply = self.rpc.send(self.rpc.request("tools/call", {"name": "slow", "arguments": {"seconds": 0.8}}), accept="application/json")
        self.assertTrue(self.rpc.headers["Content-Type"].startswith("application/json"))
        self.assertEqual(reply["result"]["structuredContent"], {"done": True})

    def test_closing_the_stream_cancels_the_call(self):
        conn, res = self.rpc.post(self.rpc.request("tools/call", {"name": "slow", "arguments": {}}))
        self.assertEqual(res.getheader("Content-Type"), "text/event-stream")
        self.assertTrue(SLOW_STARTED.wait(5))
        res.close()   # the response owns the socket of a streamed answer: this closes the connection
        conn.close()
        self.assertTrue(SLOW_CANCELLED.wait(5))                                                   # the tool was told to stop

    def test_a_session_can_cancel_its_request(self):
        self.legacy()
        msg = self.rpc.request("tools/call", {"name": "slow", "arguments": {}}, modern=False)
        box = {}
        other = HttpRpc(self.port, self.rpc.token)
        other.session = self.rpc.session

        def run():
            try:
                box["reply"] = other.send(msg, timeout=20)
            except (OSError, http.client.HTTPException) as e:
                box["closed"] = e
        t = threading.Thread(target=run)
        t.start()
        self.assertTrue(SLOW_STARTED.wait(5))
        self.rpc.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": msg["id"]}})
        self.assertTrue(SLOW_CANCELLED.wait(5))
        t.join(10)
        self.assertIsNone(box.get("reply"))                                                       # nothing is sent for a cancelled request

    def test_listen_stays_open_until_the_client_leaves(self):
        msg = self.rpc.request("subscriptions/listen", {"notifications": {"resourcesListChanged": True}})
        conn, res = self.rpc.post(msg)
        self.assertEqual((res.status, res.getheader("Content-Type")), (200, "text/event-stream"))
        text = b""
        while b"\n\n" not in text:
            text += res.read1(1024)
        ack = json.loads(text.split(b"data: ")[1].split(b"\n")[0])
        self.assertEqual(ack["method"], "notifications/subscriptions/acknowledged")
        self.assertEqual(ack["params"]["_meta"]["io.modelcontextprotocol/subscriptionId"], msg["id"])
        self.assertIn(b": keep-alive", res.read1(1024) + res.read1(1024))
        self.assertTrue(self.server.busy(None) or any(True for _ in self.server._inflight))
        res.close()   # the response owns the socket of a streamed answer: this closes the connection
        conn.close()
        for _ in range(50):
            if not self.server._inflight:
                break
            time.sleep(0.1)
        self.assertEqual(self.server._inflight, {})

    # ---- the page's routes for AI apps
    def test_the_clients_routes_use_the_installers(self):
        status, body, _ = self.api("GET", "/api/mcp/clients")
        rows = {c["id"]: c for c in body["clients"]}
        self.assertEqual(list(rows), [c.id for c in clients.CLIENTS])
        self.assertFalse(rows["cursor"]["configured"])
        self.assertIn(self.rpc.token, rows["cursor"]["httpSnippet"])
        status, body, _ = self.api("POST", "/api/mcp/clients/cursor/install", {})
        home = clients.DEFAULT_ENV.home
        self.assertEqual((status, body["changed"], body["path"]), (200, True, str(home / ".cursor" / "mcp.json")))
        self.assertEqual(json.loads((home / ".cursor" / "mcp.json").read_text())["mcpServers"]["apiman"]["command"], sys.executable and str(Path(sys.executable).resolve()))
        status, body, _ = self.api("POST", "/api/mcp/clients/cursor/install", {"transport": "http"})
        entry = json.loads((home / ".cursor" / "mcp.json").read_text())["mcpServers"]["apiman"]
        self.assertEqual(entry, {"url": f"http://127.0.0.1:{self.port}/mcp", "headers": {"Authorization": f"Bearer {self.rpc.token}"}})
        self.assertEqual((body["transport"], body["upToDate"]), ("http", True))
        status, body, _ = self.api("POST", "/api/mcp/clients/cursor/uninstall", {})
        self.assertEqual((status, body["changed"], body["configured"]), (200, True, False))
        self.assertEqual(self.api("POST", "/api/mcp/clients/nope/install", {})[0], 400)
        self.assertEqual(self.api("POST", "/api/mcp/clients/chatgpt/install", {})[0], 400)
        status, data, res = self.api("GET", "/api/mcp/clients/claude-desktop/bundle")
        self.assertEqual((status, res.getheader("Content-Type")), (200, "application/zip"))
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            manifest = json.loads(z.read("manifest.json"))
            self.assertEqual((manifest["name"], manifest["server"]["type"], manifest["server"]["entry_point"]), ("apiman", "node", "server/index.js"))
            self.assertIn("mcp_server.py", manifest["server"]["mcp_config"]["env"]["APIMAN_MCP_COMMAND"])
            self.assertIn("spawn(command, args", z.read("server/index.js").decode())


class MaskingTest(unittest.TestCase):
    """context.Masker: what every result goes through."""

    def test_saved_secrets_are_found_and_short_ordinary_values_are_left(self):
        from backend.mcp import context
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "environments"))
            Path(d, "environments", "Prod.json").write_text(json.dumps({"name": "Prod", "values": [
                {"key": "api_key", "value": "prod-key-12345678"}, {"key": "session_timeout", "value": "300"}, {"key": "region", "value": "eu-west-1"},
                {"key": "pin", "value": "4711", "type": "secret"}, {"key": "token", "value": "{{other}}"}]}))
            Path(d, "col.json").write_text(json.dumps({"info": {"name": "C", "schema": stores.SCHEMA_V21}, "variable": [{"key": "clientSecret", "value": "col-secret-abcdef"}],
                                                       "item": [{"name": "F", "auth": {"type": "basic", "basic": [{"key": "username", "value": "bob"}, {"key": "password", "value": "folder-pass-1"}]},
                                                                 "item": [{"name": "R", "request": {"method": "GET", "url": "https://x.example",
                                                                                                   "auth": {"type": "apikey", "apikey": [{"key": "value", "value": "req-key-xyz"}]}}}]}]}))
            app = ApiMan(d)
            self.assertEqual(set(context.saved_secrets(app)), {"prod-key-12345678", "4711", "col-secret-abcdef", "folder-pass-1", "req-key-xyz"})
            m = context.Masker(app, {"extra-one"})
            out = m.value({"a": "x prod-key-12345678 y", "b": ["4711", 4711, None, True], "status": 300, "region": "eu-west-1", "note": "300 extra-one bob",
                           "Authorization": "anything", "nested": {"set-cookie": "sid=1", "tokens": 12, "password": ""}})
            self.assertEqual(out, {"a": "x ••• y", "b": ["•••", 4711, None, True], "status": 300, "region": "eu-west-1", "note": "300 ••• bob",
                                   "Authorization": "•••", "nested": {"set-cookie": "•••", "tokens": 12, "password": ""}})
            self.assertEqual(m.hide("https://h/?k=prod-key-12345678&p=folder-pass-1"), "https://h/?k=•••&p=•••")


# ---------------------------------------------------------------- AI apps
OTHER = {"command": "npx", "args": ["-y", "other-server"]}
EXPECTED = {  # (client, os) -> the config file, relative to the fake home; from each app's documentation (docs/mcp.md)
    ("claude-desktop", "darwin"): "Library/Application Support/Claude/claude_desktop_config.json",
    ("claude-desktop", "win32"): "AppData/Roaming/Claude/claude_desktop_config.json",
    ("claude-desktop", "linux"): ".config/Claude/claude_desktop_config.json",
    ("cursor", "darwin"): ".cursor/mcp.json", ("cursor", "win32"): ".cursor/mcp.json", ("cursor", "linux"): ".cursor/mcp.json",
    ("vscode", "darwin"): ".copilot/mcp-config.json", ("vscode", "win32"): ".copilot/mcp-config.json", ("vscode", "linux"): ".copilot/mcp-config.json",
    ("windsurf", "darwin"): ".config/devin/mcp_config.json", ("windsurf", "win32"): "AppData/Roaming/devin/mcp_config.json", ("windsurf", "linux"): ".config/devin/mcp_config.json",
    ("zed", "darwin"): ".config/zed/settings.json", ("zed", "win32"): "AppData/Roaming/Zed/settings.json", ("zed", "linux"): ".config/zed/settings.json",
    ("gemini-cli", "darwin"): ".gemini/settings.json", ("gemini-cli", "win32"): ".gemini/settings.json", ("gemini-cli", "linux"): ".gemini/settings.json",
    ("codex", "darwin"): ".codex/config.toml", ("codex", "win32"): ".codex/config.toml", ("codex", "linux"): ".codex/config.toml",
    ("cline", "darwin"): ".cline/data/settings/cline_mcp_settings.json", ("cline", "win32"): ".cline/data/settings/cline_mcp_settings.json",
    ("cline", "linux"): ".cline/data/settings/cline_mcp_settings.json",
}
KEYS = {"zed": "context_servers", "codex": "mcp_servers"}


class ClientsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name, "home").resolve()
        self.home.mkdir()
        self.root = Path(self.tmp.name, "data").resolve()
        self.root.mkdir()
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def env(self, platform="linux", environ=None, which=None):
        env = environ or {}
        if platform == "win32" and "APPDATA" not in env:
            env = {**env, "APPDATA": str(self.home / "AppData" / "Roaming")}
        return clients.Env(home=self.home, platform=platform, environ=env, which=which or (lambda name: None), run=self.fake_run)

    def fake_run(self, argv, **kw):
        self.calls.append(argv)
        class R:
            returncode, stdout, stderr = 0, "", ""
        return R()

    def parsed(self, client, path):
        import tomllib
        text = path.read_text("utf-8")
        doc = tomllib.loads(text) if client == "codex" else configfiles.parse_jsonc(text)[0].value
        return doc[KEYS.get(client, "mcpServers")]

    def seed(self, client, path):
        """The app's config as a user might have it: another server, other settings, and comments where the format has them."""
        path.parent.mkdir(parents=True, exist_ok=True)
        if client == "codex":
            text = '# my codex\nmodel = "gpt-5"\n\n[mcp_servers.other]\ncommand = "npx"\nargs = ["-y", "other-server"]\n\n[mcp_servers.other.env]\nKEY = "v"\n\n[profiles.fast]\nmodel = "mini"\n'
        elif client == "zed":
            text = '// Zed settings\n{\n  "theme": "One Dark", // mine\n  "context_servers": {\n    /* another */\n    "other": { "command": "npx", "args": ["-y", "other-server"], },\n  },\n  "tab_size": 2,\n}\n'
        else:
            text = json.dumps({"theme": "dark", KEYS.get(client, "mcpServers"): {"other": OTHER}, "last": [1, 2]}, indent=4) + "\n"
        path.write_text(text, "utf-8")
        return text

    def test_every_app_on_every_system_is_written_where_its_docs_say(self):
        for (client, platform), rel in EXPECTED.items():
            with self.subTest(client=client, platform=platform):
                env = self.env(platform)
                path = self.home / rel
                if path.exists():
                    path.unlink()
                before = clients.describe(clients.BY_ID[client], self.root, env=env)
                self.assertEqual((before["path"], before["configured"]), (str(path), False))
                r = clients.install(client, self.root, env=env)
                self.assertEqual((r["changed"], r["configured"], r["upToDate"], r["backup"], r["transport"]), (True, True, True, None, "stdio"))
                entry = self.parsed(client, path)["apiman"]
                self.assertEqual((entry["command"], entry["args"]), (str(Path(sys.executable).resolve()), [str(config.HERE / "mcp_server.py"), "--data", str(self.root)]))
                if os.name == "posix":
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)                    # a new file is owner-only
                self.assertTrue(clients.describe(clients.BY_ID[client], self.root, env=env)["installed"])

    def test_install_keeps_everything_else_is_idempotent_and_uninstall_restores_the_file(self):
        for client in sorted({c for c, _ in EXPECTED}):
            with self.subTest(client=client):
                env = self.env("linux")
                path = self.home / EXPECTED[(client, "linux")]
                original = self.seed(client, path)
                os.chmod(path, 0o640)
                r = clients.install(client, self.root, env=env)
                backup = Path(r["backup"])
                self.assertEqual(backup.read_text("utf-8"), original)                              # the original, kept
                servers = self.parsed(client, path)
                self.assertEqual(set(servers), {"other", "apiman"})                                # the user's server is still there
                self.assertEqual(servers["other"]["args"], ["-y", "other-server"])
                text = path.read_text("utf-8")
                for line in original.splitlines():
                    self.assertIn(line.rstrip(","), text)                                          # comments, order and formatting untouched
                if os.name == "posix":
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)                     # the file keeps its mode
                mtime = path.stat().st_mtime_ns
                again = clients.install(client, self.root, env=env)
                self.assertEqual((again["changed"], path.read_text("utf-8"), path.stat().st_mtime_ns), (False, text, mtime))   # no diff, not even a write
                changed = clients.install(client, Path(self.tmp.name, "elsewhere"), env=env)       # another data folder: the entry is updated in place
                self.assertTrue(changed["changed"])
                self.assertEqual(set(self.parsed(client, path)), {"other", "apiman"})
                self.assertEqual(backup.read_text("utf-8"), original)                              # backed up once, never overwritten
                gone = clients.uninstall(client, self.root, env=env)
                self.assertEqual((gone["changed"], gone["configured"]), (True, False))
                self.assertEqual(path.read_text("utf-8"), original)                                # byte for byte what the user had
                self.assertFalse(clients.uninstall(client, self.root, env=env)["changed"])

    def test_http_entries_carry_the_url_and_token_where_the_app_takes_a_header(self):
        shapes = {"cursor": ("url", "headers"), "vscode": ("url", "headers"), "windsurf": ("serverUrl", "headers"), "zed": ("url", "headers"),
                  "gemini-cli": ("httpUrl", "headers"), "codex": ("url", "http_headers"), "cline": ("url", "headers")}
        for client, (url_key, header_key) in shapes.items():
            with self.subTest(client=client):
                env = self.env("linux")
                r = clients.install(client, self.root, port=5577, token="tok-123", transport="http", env=env)
                entry = self.parsed(client, Path(r["path"]))["apiman"]
                self.assertEqual((entry[url_key], entry[header_key]), ("http://127.0.0.1:5577/mcp", {"Authorization": "Bearer tok-123"}))
                self.assertEqual((r["transport"], r["upToDate"]), ("http", True))
        with self.assertRaisesRegex(ValueError, "not over HTTP"):
            clients.install("claude-desktop", self.root, port=5577, token="t", transport="http", env=self.env())
        with self.assertRaisesRegex(ValueError, "needs ApiMan running"):
            clients.install("cursor", self.root, transport="http", env=self.env())

    def test_environment_variables_move_the_files_as_documented(self):
        xdg = self.home / "xdg"
        env = self.env("linux", {"XDG_CONFIG_HOME": str(xdg), "COPILOT_HOME": str(self.home / "cp"), "CLINE_MCP_SETTINGS_PATH": str(self.home / "c" / "mcp.json")})
        self.assertEqual(clients.install("claude-desktop", self.root, env=env)["path"], str(xdg / "Claude" / "claude_desktop_config.json"))
        self.assertEqual(clients.install("windsurf", self.root, env=env)["path"], str(xdg / "devin" / "mcp_config.json"))
        self.assertEqual(clients.install("zed", self.root, env=env)["path"], str(xdg / "zed" / "settings.json"))
        self.assertEqual(clients.install("vscode", self.root, env=env)["path"], str(self.home / "cp" / "mcp-config.json"))
        self.assertEqual(clients.install("cline", self.root, env=env)["path"], str(self.home / "c" / "mcp.json"))
        mac = self.env("darwin", {"XDG_CONFIG_HOME": str(xdg)})
        self.assertEqual(clients.describe(clients.BY_ID["zed"], self.root, env=mac)["path"], str(self.home / ".config" / "zed" / "settings.json"))  # macOS: always ~/.config/zed

    def test_a_broken_file_is_left_alone(self):
        path = self.home / ".cursor" / "mcp.json"
        path.parent.mkdir()
        for bad in ('{"mcpServers": {', '[1, 2]', '{"mcpServers": []}', "\xff\xfe".encode("latin-1")):
            path.write_bytes(bad if isinstance(bad, bytes) else bad.encode())
            with self.assertRaises(ValueError):
                clients.install("cursor", self.root, env=self.env())
            self.assertEqual(path.read_bytes(), bad if isinstance(bad, bytes) else bad.encode())
            self.assertFalse(path.with_name("mcp.json.apiman-backup").exists())
        self.assertIn("problem", clients.describe(clients.BY_ID["cursor"], self.root, env=self.env()))
        toml = self.home / ".codex" / "config.toml"
        toml.parent.mkdir()
        for bad in ('model = \n', 'mcp_servers = { apiman = { command = "old" } }\n'):
            toml.write_text(bad)
            with self.assertRaises(ValueError):
                clients.install("codex", self.root, env=self.env())
            self.assertEqual(toml.read_text(), bad)

    @unittest.skipUnless(hasattr(os, "symlink") and os.name == "posix", "needs symlinks")
    def test_a_link_leading_outside_the_expected_folder_is_refused(self):
        outside = Path(self.tmp.name, "outside")
        outside.mkdir()
        (outside / "victim.json").write_text('{"mcpServers": {}}')
        (self.home / ".cursor").mkdir()
        os.symlink(outside / "victim.json", self.home / ".cursor" / "mcp.json")
        with self.assertRaisesRegex(ValueError, "leads outside"):
            clients.install("cursor", self.root, env=self.env())
        self.assertEqual((outside / "victim.json").read_text(), '{"mcpServers": {}}')
        os.symlink(outside, self.home / ".gemini")                                                 # a folder on the way that is a link out
        with self.assertRaisesRegex(ValueError, "leads outside"):
            clients.install("gemini-cli", self.root, env=self.env())
        self.assertEqual(sorted(p.name for p in outside.iterdir()), ["victim.json"])
        with self.assertRaisesRegex(ValueError, "leads outside"):
            clients.uninstall("cursor", self.root, env=self.env())
        dotfiles = self.home / "dotfiles"                                                          # a link that stays inside the home folder is the user's own
        dotfiles.mkdir()
        (dotfiles / "codex.toml").write_text('model = "x"\n')
        (self.home / ".codex").mkdir()
        os.symlink(dotfiles / "codex.toml", self.home / ".codex" / "config.toml")
        self.assertTrue(clients.install("codex", self.root, env=self.env())["changed"])
        self.assertTrue((self.home / ".codex" / "config.toml").is_symlink())                       # still a link, and its target was edited
        self.assertIn("[mcp_servers.apiman]", (dotfiles / "codex.toml").read_text())

    def test_claude_code_is_set_up_through_its_own_command(self):
        with self.assertRaisesRegex(ValueError, "claude mcp add-json apiman"):
            clients.install("claude-code", self.root, env=self.env())                              # no claude here: the command to run is given
        self.assertEqual(self.calls, [])
        env = self.env(which=lambda name: "/usr/bin/claude" if name == "claude" else None)
        r = clients.install("claude-code", self.root, env=env)
        self.assertTrue(r["changed"])
        self.assertEqual(self.calls[0][:4], ["claude", "mcp", "add-json", "apiman"])
        self.assertEqual(json.loads(self.calls[0][4]), {"type": "stdio", "command": str(Path(sys.executable).resolve()),
                                                         "args": [str(config.HERE / "mcp_server.py"), "--data", str(self.root)]})
        self.assertEqual(self.calls[0][5:], ["--scope", "user"])
        self.assertFalse((self.home / ".claude.json").exists())                                    # ApiMan never writes Claude Code's own file
        (self.home / ".claude.json").write_text(json.dumps({"mcpServers": {"apiman": json.loads(self.calls[0][4])}}))
        d = clients.describe(clients.BY_ID["claude-code"], self.root, env=env)
        self.assertEqual((d["configured"], d["upToDate"], d["available"]), (True, True, True))
        custom = self.env(environ={"CLAUDE_CONFIG_DIR": str(self.home / "cc")}, which=lambda name: "/usr/bin/claude")
        self.assertFalse(clients.describe(clients.BY_ID["claude-code"], self.root, env=custom)["configured"])      # a custom config folder is where Claude Code keeps it
        (self.home / "cc").mkdir()
        (self.home / "cc" / ".claude.json").write_text((self.home / ".claude.json").read_text())
        self.assertTrue(clients.describe(clients.BY_ID["claude-code"], self.root, env=custom)["upToDate"])
        clients.uninstall("claude-code", self.root, env=env)
        self.assertEqual(self.calls[-1], ["claude", "mcp", "remove", "apiman", "--scope", "user"])

    def test_links_and_apps_apiman_cannot_write_to(self):
        rows = {c["id"]: c for c in clients.status(self.root, env=self.env())}
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(rows["cursor"]["link"]).query)
        self.assertTrue(rows["cursor"]["link"].startswith("cursor://anysphere.cursor-deeplink/mcp/install?"))
        self.assertEqual((q["name"], json.loads(base64.b64decode(q["config"][0]))["args"][0]), (["apiman"], str(config.HERE / "mcp_server.py")))
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(rows["lm-studio"]["link"]).query)
        self.assertTrue(rows["lm-studio"]["link"].startswith("lmstudio://add_mcp?"))
        self.assertEqual(json.loads(base64.b64decode(q["config"][0]))["command"], str(Path(sys.executable).resolve()))
        self.assertEqual((rows["lm-studio"]["method"], rows["chatgpt"]["method"]), ("link", "manual"))
        for client in ("lm-studio", "chatgpt"):
            with self.assertRaises(ValueError):
                clients.install(client, self.root, env=self.env())
        self.assertEqual(list(self.home.iterdir()), [])                                            # nothing was written anywhere
        self.assertIn("public HTTPS", rows["chatgpt"]["note"])
        self.assertFalse(any(r["installed"] for r in rows.values()))                               # an empty home: no app found

    def test_the_command_line(self):
        out = io.StringIO()
        self.assertEqual(clients.cli(["--list", "--data", str(self.root)], env=self.env(), out=out), 0)
        self.assertIn("cursor", out.getvalue())
        self.assertIn("not set up", out.getvalue())
        out = io.StringIO()
        self.assertEqual(clients.cli(["cursor", "--data", str(self.root)], env=self.env(), out=out), 0)
        self.assertIn("ApiMan added to Cursor", out.getvalue())
        out = io.StringIO()
        self.assertEqual(clients.cli(["cursor", "--data", str(self.root)], env=self.env(), out=out), 0)
        self.assertIn("already in Cursor", out.getvalue())
        (self.home / ".gemini").mkdir()
        out = io.StringIO()
        self.assertEqual(clients.cli(["all", "--data", str(self.root)], env=self.env(), out=out), 0)     # every app found here
        self.assertIn("Gemini CLI", out.getvalue())
        self.assertNotIn("Zed", out.getvalue())
        out = io.StringIO()
        self.assertEqual(clients.cli(["cursor", "--uninstall", "--data", str(self.root)], env=self.env(), out=out), 0)
        self.assertIn("removed from Cursor", out.getvalue())
        out = io.StringIO()
        self.assertEqual(clients.cli(["lm-studio", "--data", str(self.root)], env=self.env(), out=out), 1)
        self.assertIn("lmstudio://add_mcp", out.getvalue())
        out = io.StringIO()
        self.assertEqual(clients.cli(["nope", "--data", str(self.root)], env=self.env(), out=out), 1)


class ConfigFilesTest(unittest.TestCase):
    E = {"command": "/Applications/ApiMan.app/Contents/MacOS/ApiMan", "args": ["mcp"]}

    def test_jsonc_edits_touch_only_the_entry(self):
        cases = ['{\n  "mcpServers": {\n    "a": {"command": "x"}\n  },\n  "z": 1\n}\n', '{"z": 1}', '{\n\t"mcpServers": {}\n}', '{}', "  \n",
                 '// c\n{\n  "z": 1, // t\n  "mcpServers": {\n    "a": { "command": "x", },\n  },\n}\n', '{"mcpServers":{"a":{"u":"é\\u00e9"}}}',
                 '{\r\n  "mcpServers": {\r\n    "a": {}\r\n  }\r\n}\r\n']
        for text in cases:
            with self.subTest(text=text):
                before = configfiles.parse_jsonc(text)[0].value
                new = configfiles.jsonc_set(text, ["mcpServers", "apiman"], self.E)
                after = configfiles.parse_jsonc(new)[0].value
                self.assertEqual(after["mcpServers"]["apiman"], self.E)
                self.assertEqual({k: v for k, v in after["mcpServers"].items() if k != "apiman"}, before.get("mcpServers", {}))
                self.assertEqual({k: v for k, v in after.items() if k != "mcpServers"}, {k: v for k, v in before.items() if k != "mcpServers"})
                self.assertEqual(configfiles.jsonc_set(new, ["mcpServers", "apiman"], self.E), new)
                removed = configfiles.jsonc_remove(new, ["mcpServers", "apiman"])
                self.assertNotIn("apiman", configfiles.parse_jsonc(removed)[0].value.get("mcpServers", {}))
                if "mcpServers" in before and text.strip():
                    self.assertEqual(removed, text)
        for bad in ('{"a": 1', '{"a" 1}', '{"a": 1} x', "{'a': 1}", '{"a": /* never ends'):
            with self.assertRaises(ValueError):
                configfiles.parse_jsonc(bad)

    def test_toml_edits_touch_only_the_table(self):
        import tomllib
        cases = ['', 'model = "x"\n', 'model = "x"', '[mcp_servers.a]\ncommand = "x"\n\n[mcp_servers.a.env]\nK = "v"\n\n[other]\nz = 1\n',
                 '[mcp_servers."apiman"]\ncommand = "old"\n\n[mcp_servers.apiman.env]\nA = "1"\n\n[z]\nq = 1\n', '[[arr]]\nx = 1\n\n[mcp_servers.b]\nurl = "u"\n']
        entry = {"command": "C:\\Program Files\\ApiMan\\ApiMan.exe", "args": ["mcp", "--data", 'D:\\my "data"']}
        for text in cases:
            with self.subTest(text=text):
                before = tomllib.loads(text)
                new = configfiles.toml_set(text, "mcp_servers", "apiman", entry)
                after = tomllib.loads(new)
                self.assertEqual(after["mcp_servers"]["apiman"], entry)
                self.assertEqual({k: v for k, v in after["mcp_servers"].items() if k != "apiman"}, {k: v for k, v in before.get("mcp_servers", {}).items() if k != "apiman"})
                self.assertEqual({k: v for k, v in after.items() if k != "mcp_servers"}, {k: v for k, v in before.items() if k != "mcp_servers"})
                self.assertEqual(configfiles.toml_set(new, "mcp_servers", "apiman", entry), new)
                removed = tomllib.loads(configfiles.toml_remove(new, "mcp_servers", "apiman"))
                self.assertNotIn("apiman", removed.get("mcp_servers", {}))
                if "apiman" not in before.get("mcp_servers", {}) and text.endswith("\n"):
                    self.assertEqual(configfiles.toml_remove(new, "mcp_servers", "apiman"), text)


# ---------------------------------------------------------------- full access: the tools that create, change, run and commit
import shutil
import subprocess
import urllib.request

from backend.browser import find_browser

TOKEN_VALUE = "tok-live-secret-7781"


class McpToolsTest(unittest.TestCase):
    """tools_edit, tools_run, tools_git, tools_more: an assistant setting an API up from nothing, and what it must not be able to do."""

    @classmethod
    def setUpClass(cls):
        cls.echo = ThreadingHTTPServer(("127.0.0.1", 0), EchoAuth)
        threading.Thread(target=cls.echo.serve_forever, daemon=True).start()
        cls.server = protocol.Server()

    @classmethod
    def tearDownClass(cls):
        cls.echo.shutdown()
        cls.echo.server_close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = ApiMan(self.tmp.name)
        self.said = []

    def tearDown(self):
        from backend import mock
        mock.stop_all()
        self.tmp.cleanup()

    def call(self, tool, **args):
        r = self.server.handle(self.app, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}})["result"]
        text = r["content"][0]["text"]
        self.said.append(text)
        return (r.get("isError", False), text) if r.get("isError") else (False, json.loads(text))

    def ok(self, tool, **args):
        err, out = self.call(tool, **args)
        self.assertFalse(err, out)
        return out

    def refused(self, words, tool, **args):
        err, out = self.call(tool, **args)
        self.assertTrue(err, out)
        self.assertIn(words, out)

    def shop(self):
        self.ok("create_collection", name="Shop", description="The shop API")
        self.ok("create_environment", name="Dev", variables={"base": f"http://127.0.0.1:{self.echo.server_address[1]}"})
        self.ok("set_variable", environment="Dev", name="token", value=TOKEN_VALUE, secret=True)
        self.ok("save_request", collection="Shop", request="Users / Get user", url="{{base}}/users/7", auth={"type": "bearer", "token": "{{token}}"},
                tests="pm.test('status is 200', () => pm.response.to.have.status(200));")

    def test_an_api_is_set_up_from_nothing_and_used(self):
        self.shop()
        self.assertEqual(self.ok("list_requests", collection="Shop"), [{"name": "Get user", "folder": "Users", "method": "GET", "url": "{{base}}/users/7"}])
        got = self.ok("get_request", collection="Shop", request="Get user")
        self.assertEqual((got["auth"], got["tests"]), ({"type": "bearer", "token": "{{token}}"}, "pm.test('status is 200', () => pm.response.to.have.status(200));"))
        sent = self.ok("send_request", collection="Shop", request="Get user", environment="Dev")       # the secret is used…
        self.assertEqual((sent["status"], json.loads(sent["body"])["path"]), (200, "/users/7"))
        self.assertEqual(json.loads(sent["body"])["auth"], "•••")                                      # …and never comes back
        out = self.ok("save_request", collection="Shop", request="Get user", method="POST", headers={"X-Trace": "1", "Authorization": "Bearer {{token}}"},
                      body='{"sku": "A1", "qty": {{qty}}}', description="Fetch a user", preRequestScript="pm.environment.set('qty', 2);", newName="Create order")
        self.assertEqual((out["created"], out["request"], out["variables"]), (False, "Users / Create order", ["base", "qty", "token"]))
        got = self.ok("get_request", collection="Shop", request="Create order")
        self.assertEqual((got["method"], got["headers"], got["bodyType"], got["description"]), ("POST", {"X-Trace": "1", "Authorization": "Bearer {{token}}"}, "json", "Fetch a user"))
        self.assertIn("pm.test", got["tests"])                                                          # fields not given are kept
        self.ok("save_request", collection="Shop", request="Create order", tests="", bodyType="none")
        got = self.ok("get_request", collection="Shop", request="Create order")
        self.assertNotIn("tests", got)
        self.assertNotIn("body", got)
        self.ok("save_request", collection="Shop", request="Login", url="{{base}}/login", bodyType="form", form={"user": "bob", "password": "{{password}}"})
        self.assertEqual(self.ok("get_request", collection="Shop", request="Login")["form"], {"user": "bob", "password": "{{password}}"})
        self.ok("create_folder", collection="Shop", folder="Admin / Reports", auth={"type": "apikey", "key": "X-Api-Key", "value": "{{adminKey}}"})
        self.ok("save_request", collection="Shop", request="Admin / Reports / Daily", url="{{base}}/reports/:day")
        self.assertEqual(len(self.ok("list_requests", collection="Shop")), 3)
        self.assertEqual(self.ok("set_collection_auth", collection="Shop", auth={"type": "basic", "username": "bob", "password": "{{password}}"})["auth"],
                         {"type": "basic", "username": "bob", "password": "{{password}}"})
        self.assertEqual(self.ok("delete_folder", collection="Shop", folder="Admin")["requests"], 1)
        self.ok("delete_request", collection="Shop", request="Login")
        self.assertEqual(self.ok("delete_collection", collection="Shop")["requests"], 1)
        self.assertEqual(self.ok("list_collections"), [])
        self.refused("already exists", "create_environment", name="dev")
        self.ok("delete_environment", environment="Dev")
        self.refused("can't be deleted", "delete_environment", environment="globals")

    def test_a_credential_in_a_request_must_be_a_variable(self):
        self.ok("create_collection", name="Shop")
        why = "must be a variable"
        self.refused(why, "save_request", collection="Shop", request="A", url="https://x.example", auth={"type": "bearer", "token": "eyJhbGciOi.real.token"})
        self.refused(why, "save_request", collection="Shop", request="A", url="https://x.example", auth={"type": "basic", "username": "bob", "password": "hunter2"})
        self.refused(why, "save_request", collection="Shop", request="A", url="https://x.example", auth={"type": "apikey", "key": "X-Api-Key", "value": "12345"})
        self.refused(why, "save_request", collection="Shop", request="A", url="https://x.example", headers={"Authorization": "Bearer abc123"})
        self.refused(why, "save_request", collection="Shop", request="A", url="https://x.example", headers={"Cookie": "sid=1"})
        self.refused(why, "save_request", collection="Shop", request="A", url="https://x.example/y?api_key=12345")
        self.refused(why, "save_request", collection="Shop", request="A", url="https://x.example", bodyType="form", form={"password": "pw"})
        self.refused("user name and password in the URL", "save_request", collection="Shop", request="A", url="https://bob:pw@x.example/")
        self.refused(why, "set_collection_auth", collection="Shop", auth={"type": "bearer", "token": "real"})
        self.refused(why, "create_folder", collection="Shop", folder="F", auth={"type": "bearer", "token": "real"})
        self.refused("OAuth 2.0 is set up in ApiMan", "save_request", collection="Shop", request="A", url="https://x.example", auth={"type": "oauth2"})
        self.refused("looks like a secret", "create_environment", name="E", variables={"api_key": "12345678"})
        self.assertEqual(self.ok("list_requests", collection="Shop"), [])                                # nothing was saved by any of them
        self.ok("save_request", collection="Shop", request="A", url="https://x.example/y?api_key={{key}}", headers={"Authorization": "Bearer {{token}}", "Accept": "application/json"},
                auth={"type": "apikey", "key": "X-Api-Key", "value": "{{key}}", "in": "query"})
        self.refused("isn't valid JSON", "save_request", collection="Shop", request="A", body='{"a": }')
        self.refused("A new request needs a url", "save_request", collection="Shop", request="B")

    def test_no_secret_can_be_read_back_by_any_tool(self):
        self.shop()
        self.ok("set_variable", environment="globals", name="apiKey", value="glob-" + TOKEN_VALUE)        # secret by its name alone
        self.ok("set_variable", collection="Shop", name="clientSecret", value="col-" + TOKEN_VALUE, secret=True)
        self.ok("set_variable", environment="Dev", name="region", value="eu-west-1")
        self.assertEqual(self.ok("get_variables", environment="Dev")["variables"],
                         [{"name": "base", "secret": False, "value": f"http://127.0.0.1:{self.echo.server_address[1]}"}, {"name": "token", "secret": True, "value": "•••"},
                          {"name": "region", "secret": False, "value": "eu-west-1"}])
        self.assertEqual(self.ok("get_variables", environment="globals")["variables"], [{"name": "apiKey", "secret": True, "value": "•••"}])
        self.assertEqual(self.ok("get_variables", collection="Shop")["variables"], [{"name": "clientSecret", "secret": True, "value": "•••"}])
        # a credential written into a collection by hand (not through these tools) is hidden too
        path = Path(self.tmp.name) / "Shop.json"
        doc = json.loads(path.read_text())
        doc["auth"] = {"type": "bearer", "bearer": [{"key": "token", "value": "hand-" + TOKEN_VALUE}]}
        doc["item"][0]["item"][0]["request"]["header"] = [{"key": "X-Api-Key", "value": "hdr-" + TOKEN_VALUE}]
        path.write_text(json.dumps(doc))
        self.assertEqual(self.ok("get_request", collection="Shop", request="Get user")["headers"], {"X-Api-Key": "•••"})
        for tool in self.server.registry.tools.values():                                                 # every tool that only reads, with whatever arguments fit
            if tool.read_only:
                args = {k: v for k, v in {"collection": "Shop", "request": "Get user", "environment": "Dev", "path": "Shop.json", "id": "x"}.items() if k in tool.input.get("properties", {})}
                self.call(tool.name, **args)
        for uri in ("apiman://collections", "apiman://collections/Shop.json", "apiman://environments"):
            r = self.server.handle(self.app, {"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": uri}})
            self.said.append(json.dumps(r))
        self.ok("send_request", collection="Shop", request="Get user", environment="Dev")
        self.assertGreater(len(self.said), 20)
        for text in self.said:
            self.assertNotIn(TOKEN_VALUE, text)

    def test_tools_that_change_or_publish_are_marked_so_the_ai_app_asks_first(self):
        tools = {t.name: t.listing()["annotations"] for t in self.server.registry.tools.values()}
        for name in ("delete_collection", "delete_folder", "delete_request", "delete_environment", "delete_variable", "delete_monitor", "git_discard", "git_push", "open_pull_request",
                     "run_collection", "send_request", "send_http", "run_robot"):
            self.assertEqual((tools[name]["readOnlyHint"], tools[name]["destructiveHint"]), (False, True), name)
        for name in ("get_request", "get_variables", "git_status", "git_diff", "git_log", "git_branches", "list_mocks", "list_monitors", "get_settings", "list_collections"):
            self.assertEqual((tools[name]["readOnlyHint"], tools[name]["destructiveHint"]), (True, False), name)
        for name in ("create_collection", "save_request", "set_variable", "git_commit", "create_monitor", "start_mock"):
            self.assertEqual((tools[name]["readOnlyHint"], tools[name]["destructiveHint"]), (False, False), name)
        self.assertGreaterEqual(len(tools), 45)
        for name in tools:
            self.assertIn("ask the user first" if name.startswith("delete_") or name in ("git_discard", "git_push", "open_pull_request") else "", self.server.registry.tools[name].description.lower())

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_git_from_status_to_commit_branch_and_discard(self):
        self.shop()
        self.assertEqual(self.ok("git_status")["repository"], False)
        self.ok("git_init")
        for k, v in (("user.email", "t@example.com"), ("user.name", "T")):
            subprocess.run(["git", "-C", self.tmp.name, "config", k, v], check=True)
        files = [f["path"] for f in self.ok("git_status")["files"]]
        self.assertIn("Shop.json", files)
        self.assertNotIn(".apiman/secrets.json", files)                                                  # ApiMan's private folder stays out of git
        self.assertEqual(self.ok("git_commit", message="Add Shop", paths=files)["subject"], "Add Shop")
        self.assertEqual(self.ok("git_status")["files"], [])
        self.ok("save_request", collection="Shop", request="Get user", description="Fetch a user")
        diff = self.ok("git_diff", path="Shop.json")
        self.assertEqual(diff["state"], "changed")
        self.assertIn('"description": "Fetch a user"', diff["diff"])
        first = self.ok("git_branches")["current"]                                                       # main or master, as this git names it
        self.assertEqual(self.ok("git_create_branch", name="feature/docs")["branch"], "feature/docs")
        self.assertEqual(self.ok("git_branches")["current"], "feature/docs")
        self.assertEqual(self.ok("git_log", path="Shop.json")["commits"][0]["subject"], "Add Shop")
        self.assertEqual(self.ok("git_discard", paths=["Shop.json"])["discarded"], ["Shop.json"])
        self.assertNotIn("description", self.ok("get_request", collection="Shop", request="Get user"))
        self.refused("no remote", "git_push")
        self.refused("Write a commit message", "git_commit", message=" ", paths=["Shop.json"])
        self.ok("git_switch", branch=first)
        self.refused("Invalid", "git_switch", branch="--orphan=x")                                       # a branch name can't become a git option

    def test_mock_monitor_and_layout(self):
        self.shop()
        doc_path = Path(self.tmp.name) / "Shop.json"
        doc = json.loads(doc_path.read_text())
        doc["item"][0]["item"][0]["response"] = [{"name": "Found", "originalRequest": {"method": "GET", "url": "{{base}}/users/7"}, "code": 200, "status": "OK",
                                                   "header": [{"key": "Content-Type", "value": "application/json"}], "body": "{\"id\": 7}"}]
        doc_path.write_text(json.dumps(doc))
        m = self.ok("start_mock", collection="Shop")
        self.assertEqual(m["routes"], ["GET /users/7"])
        with urllib.request.urlopen(m["url"] + "/users/7", timeout=5) as r:
            self.assertEqual(json.loads(r.read()), {"id": 7})
        self.assertEqual(self.ok("list_mocks")["mocks"][0]["port"], m["port"])
        self.ok("stop_mock", collection="Shop")
        self.assertEqual(self.ok("list_mocks")["mocks"], [])
        if shutil.which("git"):
            self.ok("git_init")
            out = self.ok("create_monitor", name="Smoke", collection="Shop", environment="Dev", schedule="hourly", dryRun=True)
            self.assertEqual((out["monitor"]["name"], out["files"]), ("Smoke", []))
            self.assertIn("APIMAN_TOKEN", out["content"])                                                 # the secret is named for CI, its value isn't in the file
            self.assertNotIn(TOKEN_VALUE, out["content"])
            self.assertEqual(self.ok("list_monitors")["monitors"], [])
        self.assertEqual(self.ok("get_settings")["gitLayout"], False)
        self.ok("set_git_layout", enabled=True)
        self.assertEqual(self.ok("create_collection", name="New one")["id"], "postman/collections/New one/")
        self.assertEqual(self.ok("convert_layout", collection="Shop", to="git")["layout"], "git")
        self.assertTrue((Path(self.tmp.name) / "Shop").is_dir())
        self.assertEqual(len(self.ok("list_requests", collection="Shop")), 1)

    @unittest.skipUnless(find_browser(None), "running a collection's scripts needs Chrome, Chromium or Edge")
    def test_run_collection_runs_scripts_and_tests(self):
        self.shop()
        self.ok("save_request", collection="Shop", request="Users / Get user", preRequestScript="pm.environment.set('who', 'ada');",
                tests="pm.test('status is 200', () => pm.response.to.have.status(200));\npm.test('auth was sent', () => pm.expect(pm.response.json().auth).to.include('Bearer'));")
        self.ok("save_request", collection="Shop", request="Broken", url="{{base}}/x?who={{who}}", tests="pm.test('fails on purpose', () => pm.expect(1).to.eql(2));")
        out = self.ok("run_collection", collection="Shop", environment="Dev", timeout=120)
        self.assertEqual((out["passed"], out["failed"], out["requestErrors"], out["requests"]), (2, 1, 0, 2))
        self.assertEqual(out["results"][0]["request"], "Broken")                                          # failures first
        self.assertEqual(out["results"][0]["tests"][0]["passed"], False)
        self.assertTrue(out["results"][0]["url"].endswith("/x?who=ada"))                                  # a value a script set carried to the next request
        self.assertEqual([t["passed"] for t in out["results"][1]["tests"]], [True, True])
        self.assertNotIn(TOKEN_VALUE, json.dumps(out))
        self.refused("No collection", "run_collection", collection="Nope")
        self.refused("No data file", "run_collection", collection="Shop", dataFile="../../etc/passwd")


if __name__ == "__main__":
    unittest.main(verbosity=1)
